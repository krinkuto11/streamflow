#!/usr/bin/env python3
"""
Stream Quality Checking Utility for StreamFlow.

This module provides focused stream checking functionality using ffmpeg/ffprobe
to analyze IPTV streams. It extracts essential quality metrics:
- Resolution (width x height)
- Bitrate (kbps)
- FPS (frames per second)
- Audio codec
- Video codec

The module is designed to work with the UDI (Universal Data Index) storage
system and provides a clean, maintainable API for stream quality analysis.

Bitrate detection
-----------------
Bitrate is read first from ffmpeg's built-in progress/stats line:

    frame= 1234 fps= 30 q=28.0 size=2048kB time=00:00:41.33 bitrate= 406.1kbits/s speed=1.02x

This mirrors Dispatcharr's stream_manager._parse_ffmpeg_stats() exactly.
The stats line is the most accurate source available — ffmpeg derives it from
decoded frame timing, not raw byte counts.
If that progress bitrate is N/A for a full-length probe, final ffmpeg
bytes-read statistics are used as a conservative fallback.

ffmpeg flags used
-----------------
    -v info     Keep Input#/Stream# lines (codec, resolution, fps) while
                suppressing the debug flood that -v debug produces.
                -v warning and below suppress Stream# lines entirely.
    -stats      Force the progress/stats line to be written to stderr even
                when stderr is a pipe (not a TTY).  Without this flag the
                stats line is suppressed when running as a subprocess.
    -re         Read input at its native frame rate (real-time pacing).

With a sufficiently long analysis window (>=30 s, recommended 120 s) the
running bitrate average stabilises into a reliable reading.  If no valid
bitrate is produced but video/audio metadata is present, the stream is treated
as alive but incomplete so callers can recheck it without marking it dead.
"""

import io
import json
import logging
import math
import os
import re
import shlex
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from typing import Callable, Dict, Optional, Tuple, Any, List

from PIL import Image
from apps.core.logging_config import setup_logging
from apps.core.log_sanitizer import audit_ref as _audit_ref, scrub_urls, stream_ref, url_ref
from apps.core.stream_protocols import effective_stream_startup_buffer, has_supported_stream_protocol
from apps.core.probe_completion import (
    media_window_seconds, normalize_minimum_probe_completion_percent,
    probe_window_completion,
)
from apps.stream.audio_silence_probe import (
    SilenceProbe, audio_filter_failed, keep_audio_evidence, unknown_audio, unknown_silence,
)

logger = setup_logging(__name__)

# ── Loop probe constants ──────────────────────────────────────────────────────
# Hamming tolerance for one-shot probes is tighter than the live sidecar value
# (5) — one-shot probes see limited frame diversity so a stricter threshold
# reduces false positives without meaningful impact on recall.
# To catch loops up to 3 minutes, probe for 6 minutes (2 full cycles needed).
_LOOP_PROBE_HAMMING_TOLERANCE = 3
_LOOP_PROBE_DURATION          = 360   # 6 minutes — catches loops up to 3 min period
_LOOP_PROBE_DURATION_MIN      = 60    # enforced floor
_LOOP_PROBE_DURATION_MAX      = 720   # 12 minutes — ceiling for future flexibility

# Constants for error detection and logging
FFMPEG_HWACCEL_MODES = {
    'auto',
    'cuda',
    'd3d11va',
    'dxva2',
    'qsv',
    'vaapi',
    'vdpau',
    'videotoolbox',
}
DRI_HWACCEL_METHODS = {'drm', 'qsv', 'vaapi'}
FFMPEG_HWACCEL_FAILURE_PATTERNS = (
    'device creation failed',
    'failed to create',
    'failed setup for format',
    'hardware acceleration methods',
    'no device available',
    'no hw device',
    'cannot load',
    'cannot open',
    'unknown hwaccel',
)
EARLY_EXIT_THRESHOLD = 0.8  # Default for diagnostic/bitrate fallback timing
MAX_ERROR_LINES_TO_LOG = 5  # Maximum number of error lines to log from ffmpeg output
MAX_DEBUG_LINES_TO_LOG = 10  # Maximum number of debug lines to log from ffmpeg output

# Minimum plausible bitrate in kbps.
# ffmpeg reports 0.0 kbits/s on the very first stats line before any data
# has flowed.  Values at or below this threshold are startup artifacts and
# are ignored so they cannot be mistaken for a real (very low) bitrate.
MIN_VALID_PROGRESS_BITRATE = 10.0  # kbps

# Blank/freeze decoding can be expensive on UHD/HEVC streams. Keep the regular
# bitrate probe cheap and cap concurrent visual probes so provider/profile slots
# are not exhausted by filter work.
try:
    VISUAL_PROBE_MAX_CONCURRENCY = max(
        1,
        int(os.getenv('STREAMFLOW_VISUAL_PROBE_MAX_CONCURRENCY', '2') or '2'),
    )
except (TypeError, ValueError):
    VISUAL_PROBE_MAX_CONCURRENCY = 2
VISUAL_PROBE_DEFAULT_BLANK_SECONDS = 8
VISUAL_PROBE_DEFAULT_FREEZE_SECONDS = 10
PROBE_PREEMPT_POLL_SECONDS = 0.25
PROBE_PREEMPT_PROCESS_GRACE_SECONDS = 1.0
_VISUAL_PROBE_SEMAPHORE = threading.BoundedSemaphore(VISUAL_PROBE_MAX_CONCURRENCY)

try:
    STREAM_ANALYSIS_COMPLETION_HEADROOM_SECONDS = max(
        0,
        int(os.getenv('STREAMFLOW_STREAM_ANALYSIS_COMPLETION_HEADROOM_SECONDS', '20') or '20'),
    )
except (TypeError, ValueError):
    STREAM_ANALYSIS_COMPLETION_HEADROOM_SECONDS = 20

BLACK_START_RE = re.compile(r'black_start:(?P<start>-?[0-9]+(?:\.[0-9]+)?)')
BLACK_END_RE = re.compile(r'black_end:(?P<end>-?[0-9]+(?:\.[0-9]+)?)')
BLACK_DURATION_RE = re.compile(r'black_duration:(?P<duration>-?[0-9]+(?:\.[0-9]+)?)')
FREEZE_START_RE = re.compile(r'freeze_start:\s*(?P<start>-?[0-9]+(?:\.[0-9]+)?)')
FREEZE_END_RE = re.compile(r'freeze_end:\s*(?P<end>-?[0-9]+(?:\.[0-9]+)?)')
FREEZE_DURATION_RE = re.compile(r'freeze_duration:\s*(?P<duration>-?[0-9]+(?:\.[0-9]+)?)')
FFMPEG_TIME_RE = re.compile(r'time=(?P<hours>\d+):(?P<minutes>\d+):(?P<seconds>\d+(?:\.\d+)?)')
FFMPEG_BYTES_READ_RE = re.compile(r'Statistics:\s*(?P<bytes>\d+)\s+bytes\s+read', re.IGNORECASE)


class _BoundedProbeStderr:
    """Drain FFmpeg stderr without losing bitrate or detector evidence.

    FFmpeg's info/warning output can exceed the OS pipe buffer before a
    preemptible probe exits. Keep only the lines consumed by the analysis
    parsers plus bounded diagnostics. Detection is marked incomplete if
    its event budget is ever exceeded instead of reporting a false clean scan.
    """

    _MAX_LINE = 32768
    _METADATA_LIMIT = 65536
    _DIAGNOSTIC_HEAD_LIMIT = 16384
    _DIAGNOSTIC_TAIL_LIMIT = 32768
    _VISUAL_EVENT_LIMIT = 524288

    def __init__(self, *, visual: bool, silence: bool = False) -> None:
        self.visual = visual
        self.silence = silence
        self._pending = ''
        self._metadata = []
        self._metadata_size = 0
        self._diagnostic_head = []
        self._diagnostic_head_size = 0
        self._diagnostic_tail = deque()
        self._diagnostic_tail_size = 0
        self._events = []
        self._event_size = 0
        self._last_bitrate_line = ''
        self._last_media_line = ''
        self._last_media_time = -1.0
        self._bytes_read = 0
        self.incomplete = False

    def feed(self, chunk: str) -> None:
        self._pending += chunk
        while True:
            delimiter = re.search(r'[\r\n]', self._pending)
            if delimiter is None:
                if len(self._pending) > self._MAX_LINE:
                    # Keep the end, where FFmpeg's stats/event marker appears.
                    self._pending = self._pending[-self._MAX_LINE:]
                    # The dropped prefix can contain a Stream #...: Audio: header.
                    self.incomplete = True
                return
            line = self._pending[:delimiter.start()]
            self._pending = self._pending[delimiter.end():]
            if line:
                self._accept_line(line)

    def finish(self) -> None:
        if self._pending:
            self._accept_line(self._pending)
            self._pending = ''

    def _accept_line(self, line: str) -> None:
        line_size = len(line) + 1
        visual_event = self.visual and any(marker in line for marker in (
            'black_start:', 'black_end:', 'freeze_start:', 'freeze_end:',
        ))
        if visual_event or (self.silence and keep_audio_evidence(line)):
            if self._event_size + line_size <= self._VISUAL_EVENT_LIMIT:
                self._events.append(line)
                self._event_size += line_size
            else:
                self.incomplete = True
            return

        if 'Input #' in line or 'Output #' in line or 'Stream #' in line:
            if self._metadata_size + line_size <= self._METADATA_LIMIT:
                self._metadata.append(line)
                self._metadata_size += line_size
            else:
                self.incomplete = True
            return

        if 'bitrate=' in line and 'bits/s' in line:
            bitrate_match = re.search(
                r'bitrate=\s*([0-9]+(?:\.[0-9]+)?)\s*([kmg]?)bits/s',
                line,
                re.IGNORECASE,
            )
            if bitrate_match:
                bitrate_value = float(bitrate_match.group(1))
                unit = bitrate_match.group(2).lower()
                if unit == 'm':
                    bitrate_value *= 1000
                elif unit == 'g':
                    bitrate_value *= 1_000_000
                elif unit == '':
                    bitrate_value /= 1000
                if bitrate_value > MIN_VALID_PROGRESS_BITRATE:
                    self._last_bitrate_line = line[-self._MAX_LINE:]

        media_time = _parse_ffmpeg_progress_time(line)
        if media_time is not None and media_time >= self._last_media_time:
            self._last_media_time = media_time
            self._last_media_line = line[-self._MAX_LINE:]

        bytes_matches = list(FFMPEG_BYTES_READ_RE.finditer(line))
        if bytes_matches:
            self._bytes_read += sum(int(match.group('bytes')) for match in bytes_matches)
            return
        if media_time is not None:
            return

        # Diagnostics are useful for error classification and hardware fallback,
        # but do not need the complete provider/FFmpeg warning flood.
        bounded_line = line[:self._MAX_LINE]
        bounded_size = len(bounded_line) + 1
        if self._diagnostic_head_size + bounded_size <= self._DIAGNOSTIC_HEAD_LIMIT:
            self._diagnostic_head.append(bounded_line)
            self._diagnostic_head_size += bounded_size
        else:
            self._diagnostic_tail.append(bounded_line)
            self._diagnostic_tail_size += bounded_size
            while self._diagnostic_tail_size > self._DIAGNOSTIC_TAIL_LIMIT:
                dropped = self._diagnostic_tail.popleft()
                self._diagnostic_tail_size -= len(dropped) + 1

    def render(self) -> str:
        lines = self._metadata + self._diagnostic_head + list(self._diagnostic_tail)
        lines.extend(self._events)
        if self._last_bitrate_line:
            lines.append(self._last_bitrate_line)
        if self._last_media_line and self._last_media_line != self._last_bitrate_line:
            lines.append(self._last_media_line)
        if self._bytes_read:
            lines.append(f'Statistics: {self._bytes_read} bytes read')
        return '\n'.join(lines)


class StreamProbePreempted(Exception):
    """Raised when a real viewer needs the profile capacity used by a probe."""


def _preemption_requested(preempt_check: Callable[[], bool]) -> bool:
    """Treat an unreadable viewer state as a fail-closed preemption request."""
    try:
        return bool(preempt_check())
    except Exception:
        logger.warning(
            "Viewer preemption check failed; aborting the provider probe fail-closed"
        )
        return True


def _acquire_semaphore_with_preemption(
    semaphore: threading.Semaphore,
    preempt_check: Optional[Callable[[], bool]],
) -> None:
    """Acquire a probe slot without hiding a late real-viewer preemption.

    Provider/profile capacity is already reserved while a visual probe waits
    behind the global decode limit.  A blocking semaphore acquire would leave
    that reservation uninterruptible until another visual probe finishes.  Poll
    the viewer callback while waiting and once more after acquisition so the
    reservation can be released before any new FFmpeg process starts.
    """
    if preempt_check is None:
        semaphore.acquire()
        return

    while True:
        if _preemption_requested(preempt_check):
            raise StreamProbePreempted()
        if not semaphore.acquire(timeout=PROBE_PREEMPT_POLL_SECONDS):
            continue

        keep_slot = False
        try:
            if _preemption_requested(preempt_check):
                raise StreamProbePreempted()
            keep_slot = True
            return
        finally:
            if not keep_slot:
                semaphore.release()


def _sleep_with_preemption(
    duration: float,
    preempt_check: Optional[Callable[[], bool]],
) -> None:
    """Sleep between attempts while a reserved provider slot stays preemptible."""
    delay = max(0.0, float(duration or 0.0))
    if preempt_check is None:
        time.sleep(delay)
        return

    deadline = time.monotonic() + delay
    while True:
        if _preemption_requested(preempt_check):
            raise StreamProbePreempted()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(PROBE_PREEMPT_POLL_SECONDS, remaining))


# FourCC to common codec name mapping
FOURCC_TO_CODEC = {
    'avc1': 'h264',
    'avc3': 'h264',
    'h264': 'h264',
    'hvc1': 'hevc',
    'hev1': 'hevc',
    'hevc': 'hevc',
    'vp09': 'vp9',
    'vp08': 'vp8',
    'mp4a': 'aac',  # AAC audio in MP4 container
}


def _get_ffmpeg_extra_args() -> list:
    """
    Return extra ffmpeg args from the environment, if provided.
    """
    extra_args = os.getenv('FFMPEG_EXTRA_ARGS', '').strip()
    if not extra_args:
        return []
    try:
        return shlex.split(extra_args)
    except ValueError as exc:
        logger.warning(f"Invalid FFMPEG_EXTRA_ARGS (ignored): {exc}")
        return []


def normalize_hardware_acceleration_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return a safe, CPU-default hardware acceleration config."""
    if not isinstance(config, dict):
        return {
            'enabled': False,
            'mode': 'auto',
            'device': '',
            'allow_fallback': True,
        }

    mode = str(config.get('mode') or 'auto').strip().lower()
    enabled = bool(config.get('enabled', False))
    if mode in {'', 'none', 'disabled', 'cpu'}:
        enabled = False
        mode = 'auto'
    elif mode not in FFMPEG_HWACCEL_MODES:
        logger.warning(f"Invalid ffmpeg hardware acceleration mode '{mode}' ignored")
        enabled = False
        mode = 'auto'

    device = str(config.get('device') or '').strip()
    if device and not re.match(r'^[a-zA-Z0-9_./:\\-]+$', device):
        logger.warning("Invalid ffmpeg hardware acceleration device ignored")
        device = ''

    return {
        'enabled': enabled,
        'mode': mode,
        'device': device[:200],
        'allow_fallback': bool(config.get('allow_fallback', True)),
    }


def _parse_ffmpeg_hwaccels(output: str) -> List[str]:
    """Parse ffmpeg -hwaccels output into normalized method names."""
    methods = []
    for line in (output or '').splitlines():
        value = line.strip().lower()
        if not value or value.startswith('hardware acceleration'):
            continue
        if re.match(r'^[a-z0-9_]+$', value):
            methods.append(value)
    return sorted(set(methods))


def _is_dri_device_path(device: str) -> bool:
    """Return true when the configured ffmpeg device points at a Linux DRI device."""
    normalized = str(device or '').strip().lower()
    return normalized == '/dev/dri' or normalized.startswith('/dev/dri/')


def _default_dri_render_device() -> str:
    for minor in range(128, 136):
        candidate = f"/dev/dri/renderD{minor}"
        if os.path.exists(candidate):
            return candidate
    return "/dev/dri/renderD128"


def _resolve_ffmpeg_hwaccel_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Resolve operator config to the concrete hwaccel flags ffmpeg should see."""
    hwaccel = normalize_hardware_acceleration_config(config)
    if not hwaccel['enabled']:
        return hwaccel

    resolved = dict(hwaccel)
    device = resolved.get('device') or ''
    normalized_device = device.rstrip('/')
    if _is_dri_device_path(device):
        if normalized_device == '/dev/dri':
            resolved['device'] = _default_dri_render_device()
        if resolved['mode'] == 'auto':
            # With an explicit DRI device, make the VAAPI path observable instead
            # of leaving ffmpeg to pick an opaque "auto" backend.
            resolved['mode'] = 'vaapi'
    return resolved


def collect_hardware_acceleration_diagnostics(
    config: Optional[Dict[str, Any]],
    *,
    command_runner: Optional[Callable[[List[str], float], subprocess.CompletedProcess]] = None,
) -> Dict[str, Any]:
    """Collect non-fatal startup diagnostics for optional ffmpeg hwaccel."""
    hwaccel = normalize_hardware_acceleration_config(config)
    diagnostics: Dict[str, Any] = {
        'config': hwaccel,
        'ffmpeg_available': False,
        'ffmpeg_hwaccels': [],
        'mode_supported': False,
        'ffmpeg_error': '',
        'nvidia_checked': False,
        'nvidia_visible_devices_set': bool(os.getenv('NVIDIA_VISIBLE_DEVICES')),
        'nvidia_smi_available': False,
        'nvidia_smi_ok': False,
        'nvidia_gpus': [],
        'nvidia_error': '',
        'dri_device_configured': _is_dri_device_path(hwaccel.get('device')),
        'dri_hwaccels': [],
        'dri_available': False,
        'hardware_backend': 'cpu' if not hwaccel['enabled'] else 'unknown',
    }
    def _run(command: List[str], timeout: float) -> subprocess.CompletedProcess:
        if command_runner:
            return command_runner(command, timeout)
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True,
        )

    try:
        ffmpeg_result = _run(['ffmpeg', '-hide_banner', '-hwaccels'], 5.0)
        diagnostics['ffmpeg_available'] = ffmpeg_result.returncode == 0
        diagnostics['ffmpeg_hwaccels'] = _parse_ffmpeg_hwaccels(
            f"{ffmpeg_result.stdout or ''}\n{ffmpeg_result.stderr or ''}"
        )
        diagnostics['dri_hwaccels'] = sorted(
            method for method in diagnostics['ffmpeg_hwaccels']
            if method in DRI_HWACCEL_METHODS
        )
        diagnostics['dri_available'] = bool(diagnostics['dri_hwaccels']) and (
            diagnostics['dri_device_configured']
            or hwaccel['mode'] in {'auto', 'qsv', 'vaapi'}
        )
        if hwaccel['enabled']:
            mode = hwaccel['mode']
            diagnostics['mode_supported'] = (
                mode == 'auto' and bool(diagnostics['ffmpeg_hwaccels'])
            ) or mode in diagnostics['ffmpeg_hwaccels']
        if ffmpeg_result.returncode != 0:
            diagnostics['ffmpeg_error'] = (ffmpeg_result.stderr or ffmpeg_result.stdout or '').strip()[:300]
    except FileNotFoundError:
        diagnostics['ffmpeg_error'] = 'ffmpeg executable not found'
    except subprocess.TimeoutExpired:
        diagnostics['ffmpeg_error'] = 'ffmpeg -hwaccels timed out'
    except Exception as exc:
        diagnostics['ffmpeg_error'] = str(exc)[:300]

    should_check_nvidia = (
        (hwaccel['enabled'] and hwaccel['mode'] == 'cuda')
        or diagnostics['nvidia_visible_devices_set']
    )
    if should_check_nvidia:
        diagnostics['nvidia_checked'] = True
        try:
            nvidia_result = _run(
                ['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'],
                5.0,
            )
            diagnostics['nvidia_smi_available'] = True
            diagnostics['nvidia_smi_ok'] = nvidia_result.returncode == 0
            if nvidia_result.returncode == 0:
                diagnostics['nvidia_gpus'] = [
                    line.strip()
                    for line in (nvidia_result.stdout or '').splitlines()
                    if line.strip()
                ]
            else:
                diagnostics['nvidia_error'] = (nvidia_result.stderr or nvidia_result.stdout or '').strip()[:300]
        except FileNotFoundError:
            diagnostics['nvidia_error'] = 'nvidia-smi executable not found'
        except subprocess.TimeoutExpired:
            diagnostics['nvidia_error'] = 'nvidia-smi timed out'
        except Exception as exc:
            diagnostics['nvidia_error'] = str(exc)[:300]
    if hwaccel['enabled']:
        if diagnostics['nvidia_smi_ok'] or hwaccel['mode'] == 'cuda' or diagnostics['nvidia_visible_devices_set']:
            diagnostics['hardware_backend'] = 'nvidia'
        elif diagnostics['dri_available']:
            diagnostics['hardware_backend'] = 'dri'
        elif diagnostics['mode_supported']:
            diagnostics['hardware_backend'] = 'ffmpeg'
    return diagnostics


def _log_nvidia_diagnostics(diagnostics: Dict[str, Any]) -> None:
    if not diagnostics['nvidia_checked']:
        return
    if diagnostics['nvidia_smi_ok'] and diagnostics['nvidia_gpus']:
        logger.info(
            "NVIDIA runtime visible: NVIDIA_VISIBLE_DEVICES=%s; GPUs=%s",
            'set' if diagnostics['nvidia_visible_devices_set'] else 'not set',
            ', '.join(diagnostics['nvidia_gpus']),
        )
    else:
        logger.warning(
            "NVIDIA runtime not ready: NVIDIA_VISIBLE_DEVICES=%s; nvidia-smi=%s",
            'set' if diagnostics['nvidia_visible_devices_set'] else 'not set',
            diagnostics['nvidia_error'] or 'no GPU reported',
        )


def _log_dri_diagnostics(diagnostics: Dict[str, Any]) -> None:
    if not diagnostics.get('dri_available'):
        return
    hwaccel = diagnostics['config']
    logger.info(
        "DRI/VAAPI/QSV hardware methods reported by ffmpeg: device=%s methods=%s; "
        "reported methods still require a successful ffmpeg device init during probes",
        hwaccel['device'] or 'default',
        ', '.join(diagnostics.get('dri_hwaccels') or []),
    )


def log_hardware_acceleration_startup_diagnostics(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Log a concise startup readiness summary for optional ffmpeg hwaccel."""
    diagnostics = collect_hardware_acceleration_diagnostics(config)
    hwaccel = diagnostics['config']
    if not hwaccel['enabled']:
        logger.info("FFmpeg hardware acceleration disabled; CPU stream analysis path is active")
        _log_nvidia_diagnostics(diagnostics)
        return diagnostics

    logger.info(
        "FFmpeg hardware acceleration configured: mode=%s device=%s cpu_fallback=%s",
        hwaccel['mode'],
        hwaccel['device'] or 'default',
        hwaccel['allow_fallback'],
    )
    if diagnostics['ffmpeg_available']:
        methods = ', '.join(diagnostics['ffmpeg_hwaccels']) or 'none reported'
        logger.info("FFmpeg hardware acceleration methods available: %s", methods)
        if diagnostics['mode_supported']:
            logger.info(
                "FFmpeg hardware acceleration mode %s is reported by ffmpeg; device init is verified during probes",
                hwaccel['mode'],
            )
        else:
            logger.warning("FFmpeg hardware acceleration mode %s is not reported by ffmpeg", hwaccel['mode'])
    else:
        logger.warning("FFmpeg hardware acceleration readiness unknown: %s", diagnostics['ffmpeg_error'])

    _log_nvidia_diagnostics(diagnostics)
    _log_dri_diagnostics(diagnostics)
    return diagnostics


def _get_ffmpeg_hwaccel_args(config: Optional[Dict[str, Any]]) -> list:
    hwaccel = _resolve_ffmpeg_hwaccel_config(config)
    if not hwaccel['enabled']:
        return []

    args = []
    mode = hwaccel['mode']
    device = hwaccel.get('device') or ''
    if device and mode == 'vaapi':
        args += ['-vaapi_device', device]
    args += ['-hwaccel', mode]
    if device and mode != 'vaapi':
        args += ['-hwaccel_device', device]
    return args


def _log_ffmpeg_hwaccel_request(
    context: str,
    hwaccel_config: Dict[str, Any],
    hwaccel_args: List[str],
    *,
    decode_filters: bool = False,
) -> None:
    if not hwaccel_args:
        return
    logger.info(
        "FFmpeg %s hardware acceleration requested: mode=%s device=%s "
        "cpu_fallback=%s decode_filters=%s",
        context,
        hwaccel_config.get('mode') or 'auto',
        hwaccel_config.get('device') or 'default',
        bool(hwaccel_config.get('allow_fallback', True)),
        bool(decode_filters),
    )


def _looks_like_hwaccel_failure(output: str) -> bool:
    lowered = (output or '').lower()
    return any(pattern in lowered for pattern in FFMPEG_HWACCEL_FAILURE_PATTERNS)


def _run_ffmpeg_with_optional_fallback(
    command: List[str],
    *,
    fallback_command: Optional[List[str]],
    timeout: float,
    stdout: Any,
    stderr: Any,
    text: bool,
    context: str,
    preempt_check: Optional[Callable[[], bool]] = None,
) -> subprocess.CompletedProcess:
    def _run(command_to_run: List[str]) -> subprocess.CompletedProcess:
        if preempt_check is None:
            return subprocess.run(
                command_to_run,
                stdout=stdout,
                stderr=stderr,
                timeout=timeout,
                text=text
            )

        # Do not open a provider connection when viewer capacity is already
        # waiting.  The polling loop below covers viewers that arrive after the
        # process starts; this first check also covers commands that exit before
        # the loop gets a chance to poll them.
        if _preemption_requested(preempt_check):
            raise StreamProbePreempted()

        process = subprocess.Popen(
            command_to_run,
            stdout=stdout,
            stderr=stderr,
            text=text,
        )
        stderr_capture = None
        stderr_reader = None
        if (
            stderr == subprocess.PIPE
            and text
            and context in {'stream analysis', 'visual stream analysis'}
        ):
            stderr_capture = _BoundedProbeStderr(
                visual=context == 'visual stream analysis',
                silence='-af' in command_to_run and any(
                    'silencedetect=' in arg or 'astats=' in arg for arg in command_to_run
                ),
            )
            stderr_pipe = process.stderr
            # communicate() must not race the reader for the same pipe. The
            # reader drains while the viewer-preemption loop watches FFmpeg.
            process.stderr = None

            def _drain_stderr() -> None:
                try:
                    while chunk := stderr_pipe.read(4096):
                        stderr_capture.feed(chunk)
                except Exception as exc:
                    stderr_capture.incomplete = True
                    logger.warning("FFmpeg stderr drain failed during %s: %s", context, exc)
                finally:
                    try:
                        stderr_capture.finish()
                    except Exception as exc:
                        stderr_capture.incomplete = True
                        logger.warning("FFmpeg stderr capture failed during %s: %s", context, exc)
                    finally:
                        stderr_pipe.close()

            stderr_reader = threading.Thread(
                target=_drain_stderr,
                daemon=True,
                name=f"StreamProbe-Stderr[{context}]",
            )
            stderr_reader.start()
        deadline = time.monotonic() + timeout
        preempted = False
        timed_out = False

        try:
            while process.poll() is None:
                if _preemption_requested(preempt_check):
                    preempted = True
                    process.terminate()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    process.kill()
                    break
                time.sleep(PROBE_PREEMPT_POLL_SECONDS)

            if preempted:
                try:
                    process.communicate(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.communicate(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        logger.error(
                            "Provider probe process did not exit within the bounded "
                            "preemption cleanup window"
                        )
                raise StreamProbePreempted()

            try:
                stdout_data, stderr_data = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    stdout_data, stderr_data = process.communicate(
                        timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS
                    )
                except subprocess.TimeoutExpired:
                    logger.error(
                        "Provider probe process did not exit within the bounded timeout cleanup window"
                    )
                    stdout_data, stderr_data = '', ''
                timed_out = True

            if stderr_reader is not None:
                stderr_reader.join(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
                if stderr_reader.is_alive():
                    timed_out = True
                    stderr_capture.incomplete = True
                stderr_data = stderr_capture.render()

            if timed_out:
                raise subprocess.TimeoutExpired(
                    command_to_run,
                    timeout,
                    output=stdout_data,
                    stderr=stderr_data,
                )
            completed = subprocess.CompletedProcess(
                command_to_run,
                process.returncode,
                stdout=stdout_data,
                stderr=stderr_data,
            )
            if stderr_capture is not None:
                completed.stderr_capture_incomplete = stderr_capture.incomplete
            return completed
        finally:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    logger.error(
                        "Provider probe process remained alive after the bounded final cleanup window"
                    )
            if stderr_reader is not None:
                stderr_reader.join(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)

    try:
        result = _run(command)
    except subprocess.TimeoutExpired:
        if fallback_command:
            logger.warning(
                "FFmpeg hardware acceleration timed out during %s; retrying on CPU",
                context,
            )
            return _run(fallback_command)
        raise
    if (
        fallback_command
        and result.returncode != 0
        and _looks_like_hwaccel_failure(result.stderr or result.stdout or '')
    ):
        logger.warning(
            "FFmpeg hardware acceleration failed during %s; retrying on CPU",
            context,
        )
        return _run(fallback_command)
    return result


def _stream_analysis_timeout(
    timeout: int,
    duration: int,
    stream_startup_buffer: int,
) -> int:
    """
    Timeout for real-time ffmpeg remux probes.

    The probe intentionally uses ``-re`` so the stats bitrate reflects playback
    pace. Some high-bitrate UHD streams need a little extra time after the
    requested window for segment startup/teardown before ffmpeg exits cleanly.
    Without this completion headroom, good streams can fall back to ffprobe and
    lose bitrate even though the stream is playable.
    """
    return timeout + duration + stream_startup_buffer + STREAM_ANALYSIS_COMPLETION_HEADROOM_SECONDS


def _log_ffmpeg_errors(output: str, logger: logging.Logger, error_patterns: list) -> None:
    """
    Helper function to log ffmpeg errors with DEBUG_MODE awareness.

    In DEBUG_MODE, logs verbose error details.
    In production, only logs that errors occurred with a count.

    Args:
        output: FFmpeg stderr output to parse
        logger: Logger instance to use
        error_patterns: List of error patterns to search for
    """
    error_lines = []
    for line in output.splitlines():
        line_lower = line.lower()
        if any(pattern.lower() in line_lower for pattern in error_patterns):
            error_lines.append(line.strip())

    if error_lines:
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(f"  ffmpeg error details (DEBUG_MODE):")
            for error_line in error_lines[:MAX_DEBUG_LINES_TO_LOG]:
                logger.debug(f"     {scrub_urls(error_line)}")
        else:
            logger.warning(f"  ffmpeg encountered {len(error_lines)} error(s) (set DEBUG_MODE=true for details)")
    elif logger.isEnabledFor(logging.DEBUG):
        logger.debug(f"  Last lines of ffmpeg output (DEBUG_MODE):")
        for line in output.splitlines()[-MAX_DEBUG_LINES_TO_LOG:]:
            if line.strip():
                logger.debug(f"     {scrub_urls(line.strip())}")


def _parse_ffmpeg_progress_time(line: str) -> Optional[float]:
    """Parse ffmpeg progress time=HH:MM:SS.xx into seconds."""
    match = FFMPEG_TIME_RE.search(line)
    if not match:
        return None

    try:
        return (
            int(match.group('hours')) * 3600
            + int(match.group('minutes')) * 60
            + float(match.group('seconds'))
        )
    except (TypeError, ValueError):
        return None


def _estimate_bitrate_from_ffmpeg_bytes_read(
    output: str,
    *,
    duration: int,
    elapsed: float,
    media_time: float = 0.0,
) -> Optional[float]:
    """Estimate kbps from ffmpeg byte statistics when progress bitrate is unavailable."""
    bytes_read = 0
    for match in FFMPEG_BYTES_READ_RE.finditer(output or ''):
        try:
            bytes_read += int(match.group('bytes'))
        except (TypeError, ValueError):
            continue

    if bytes_read <= 0:
        return None

    expected_min_time = max(0.0, float(duration or 0) * EARLY_EXIT_THRESHOLD)
    usable_seconds = max(float(media_time or 0.0), float(elapsed or 0.0))
    if usable_seconds < expected_min_time:
        return None

    if usable_seconds <= 0:
        return None

    bitrate_kbps = (bytes_read * 8.0) / usable_seconds / 1000.0
    if bitrate_kbps <= MIN_VALID_PROGRESS_BITRATE:
        return None
    return bitrate_kbps


def _visual_probe_duration(
    *,
    duration: int,
    blank_check_enabled: bool,
    blank_check_min_duration: float,
    freeze_check_enabled: bool,
    freeze_check_min_duration: float,
) -> int:
    """Pick a short visual window that can prove each enabled detector threshold."""
    requested = max(1.0, float(duration or 0))
    target = 0.0
    if blank_check_enabled:
        target = max(
            target,
            float(blank_check_min_duration or 0) + 1.0,
            float(VISUAL_PROBE_DEFAULT_BLANK_SECONDS),
        )
    if freeze_check_enabled:
        target = max(
            target,
            float(freeze_check_min_duration or 0) + 1.0,
            float(VISUAL_PROBE_DEFAULT_FREEZE_SECONDS),
        )
    if target <= 0:
        return max(1, int(math.ceil(requested)))
    return max(1, int(math.ceil(target)))


def _parse_blank_detection(
    output: str,
    duration: int,
    blank_ratio_threshold: float = 0.80,
) -> Dict[str, Any]:
    """Parse ffmpeg blackdetect output into blank-screen metrics."""
    segments: List[Dict[str, float]] = []
    pending_start: Optional[float] = None
    last_media_time: float = 0.0

    for line in output.splitlines():
        progress_time = _parse_ffmpeg_progress_time(line)
        if progress_time is not None:
            last_media_time = max(last_media_time, progress_time)

        start_match = BLACK_START_RE.search(line)
        end_match = BLACK_END_RE.search(line)
        duration_match = BLACK_DURATION_RE.search(line)

        start = None
        if start_match:
            try:
                start = max(0.0, float(start_match.group('start')))
                pending_start = start
            except (TypeError, ValueError):
                start = None

        if not end_match:
            continue

        try:
            end = max(0.0, float(end_match.group('end')))
        except (TypeError, ValueError):
            pending_start = None
            continue

        segment_start = start if start is not None else pending_start
        segment_duration = None
        if duration_match:
            try:
                segment_duration = max(0.0, float(duration_match.group('duration')))
            except (TypeError, ValueError):
                segment_duration = None

        if segment_start is None and segment_duration is not None:
            segment_start = max(0.0, end - segment_duration)
        elif segment_start is None:
            segment_start = 0.0

        if segment_duration is None:
            segment_duration = max(0.0, end - segment_start)

        segments.append({
            'start': round(segment_start, 3),
            'end': round(end, 3),
            'duration': round(segment_duration, 3),
        })
        pending_start = None

    if pending_start is not None:
        observed_end = max(float(duration or 0), last_media_time, pending_start)
        segments.append({
            'start': round(pending_start, 3),
            'end': round(observed_end, 3),
            'duration': round(max(0.0, observed_end - pending_start), 3),
        })

    blank_duration = sum(segment.get('duration', 0.0) for segment in segments)
    probe_duration = float(duration or 0)
    if probe_duration > 0:
        blank_duration = min(blank_duration, probe_duration)
        blank_ratio = min(1.0, blank_duration / probe_duration)
    else:
        blank_ratio = 0.0

    return {
        'blank_probe_ran': True,
        'blank_detected': blank_ratio >= blank_ratio_threshold,
        'blank_duration_secs': round(blank_duration, 3),
        'blank_ratio': round(blank_ratio, 4),
        'blank_segments': segments,
    }


def _parse_freeze_detection(
    output: str,
    duration: int,
    freeze_ratio_threshold: float = 0.80,
) -> Dict[str, Any]:
    """Parse ffmpeg freezedetect output into frozen-picture metrics."""
    segments: List[Dict[str, float]] = []
    pending_start: Optional[float] = None
    last_media_time: float = 0.0

    for line in output.splitlines():
        progress_time = _parse_ffmpeg_progress_time(line)
        if progress_time is not None:
            last_media_time = max(last_media_time, progress_time)

        start_match = FREEZE_START_RE.search(line)
        end_match = FREEZE_END_RE.search(line)
        duration_match = FREEZE_DURATION_RE.search(line)

        start = None
        if start_match:
            try:
                start = max(0.0, float(start_match.group('start')))
                pending_start = start
            except (TypeError, ValueError):
                start = None

        if not end_match:
            continue

        try:
            end = max(0.0, float(end_match.group('end')))
        except (TypeError, ValueError):
            pending_start = None
            continue

        segment_start = start if start is not None else pending_start
        segment_duration = None
        if duration_match:
            try:
                segment_duration = max(0.0, float(duration_match.group('duration')))
            except (TypeError, ValueError):
                segment_duration = None

        if segment_start is None and segment_duration is not None:
            segment_start = max(0.0, end - segment_duration)
        elif segment_start is None:
            segment_start = 0.0

        if segment_duration is None:
            segment_duration = max(0.0, end - segment_start)

        segments.append({
            'start': round(segment_start, 3),
            'end': round(end, 3),
            'duration': round(segment_duration, 3),
        })
        pending_start = None

    if pending_start is not None:
        observed_end = max(float(duration or 0), last_media_time, pending_start)
        segments.append({
            'start': round(pending_start, 3),
            'end': round(observed_end, 3),
            'duration': round(max(0.0, observed_end - pending_start), 3),
        })

    freeze_duration = sum(segment.get('duration', 0.0) for segment in segments)
    probe_duration = float(duration or 0)
    if probe_duration > 0:
        freeze_duration = min(freeze_duration, probe_duration)
        freeze_ratio = min(1.0, freeze_duration / probe_duration)
    else:
        freeze_ratio = 0.0

    return {
        'freeze_probe_ran': True,
        'freeze_detected': freeze_ratio >= freeze_ratio_threshold,
        'freeze_duration_secs': round(freeze_duration, 3),
        'freeze_ratio': round(freeze_ratio, 4),
        'freeze_segments': segments,
    }


def _extract_codec_from_line(line: str, codec_type: str) -> Optional[str]:
    """
    Extract codec from FFmpeg output line with robust handling of wrapped codecs.

    Examples:
        "Video: wrapped_avframe (avc1 / 0x31637661), yuv420p" -> "avc1"
        "Video: h264, yuv420p, 1920x1080" -> "h264"
        "Audio: wrapped_avframe (aac)" -> "aac"
        "Audio: aac, 48000 Hz, stereo" -> "aac"

    Args:
        line: FFmpeg output line containing stream information
        codec_type: Either 'Video' or 'Audio'

    Returns:
        Extracted codec name, or None if parsing fails
    """
    pattern = rf'{codec_type}:\s*([a-zA-Z0-9_-]+)'
    codec_match = re.search(pattern, line)

    if not codec_match:
        return None

    codec = codec_match.group(1).strip()
    logger.debug(f"  Initial codec extraction: '{codec}'")

    wrapper_codecs = {'wrapped_avframe', 'unknown', 'none', 'null'}

    if codec.lower() in wrapper_codecs:
        logger.debug(f"  Detected wrapper codec '{codec}', looking for actual codec in parentheses")

        paren_pattern = rf'{re.escape(codec)}\s*\(([^)]+)\)'
        paren_match = re.search(paren_pattern, line, re.IGNORECASE)

        if paren_match:
            paren_content = paren_match.group(1).strip()
            logger.debug(f"  Found parentheses content: '{paren_content}'")

            tokens = re.split(r'[/,\s]+', paren_content)
            for token in tokens:
                token = token.strip()
                if token and not token.startswith('0x') and re.match(r'^[a-zA-Z0-9_-]+$', token):
                    logger.debug(f"  Extracted actual codec from parentheses: '{token}'")
                    return token

            logger.debug(f"  No valid codec found in parentheses")
            return None
        else:
            logger.debug(f"  No parentheses found after wrapper codec")
            return None

    if codec.isdigit():
        logger.debug(f"  Codec '{codec}' is purely numeric, likely a channel count. Returning None.")
        return None

    return codec


def _sanitize_codec_name(codec: str) -> str:
    """
    Sanitize codec name to filter out invalid or placeholder codec names.
    Also normalizes FourCC codes to common codec names (e.g., avc1 -> h264).

    Args:
        codec: The raw codec name extracted from ffmpeg output

    Returns:
        Sanitized codec name, or 'N/A' if invalid
    """
    if not codec:
        return 'N/A'

    invalid_codecs = {
        'wrapped_avframe',
        'none',
        'unknown',
        'null',
    }

    codec_lower = codec.lower()
    if codec_lower in invalid_codecs:
        logger.debug(f"  Filtered out invalid codec: {codec}")
        return 'N/A'

    normalized = FOURCC_TO_CODEC.get(codec_lower, codec)
    if normalized != codec:
        logger.debug(f"  Normalized codec {codec} -> {normalized}")

    return normalized


def _get_hdr_metadata(url: str, timeout: int = 10, user_agent: str = 'VLC/3.0.14') -> Optional[Dict[str, str]]:
    """
    Get HDR metadata from a stream using ffprobe with JSON output.

    Args:
        url: Stream URL to analyze
        timeout: Timeout in seconds for the ffprobe operation
        user_agent: User agent string to use for HTTP requests

    Returns:
        Dictionary with HDR metadata fields, or None if extraction fails
    """
    logger.debug(f"Extracting HDR metadata with ffprobe for: {url_ref(url)}")
    command = [
        'ffprobe',
        '-user_agent', user_agent,
        '-v', 'quiet',
        '-show_entries', 'stream=color_space,color_primaries,color_transfer,pix_fmt,profile',
        '-of', 'json',
        url
    ]

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True
        )

        if result.stdout:
            data = json.loads(result.stdout)
            streams = data.get('streams', [])

            for stream in streams:
                if stream.get('pix_fmt') or stream.get('profile'):
                    logger.debug(f"  Found video stream with metadata: {stream}")
                    return {
                        'color_transfer': stream.get('color_transfer'),
                        'color_primaries': stream.get('color_primaries'),
                        'color_space': stream.get('color_space'),
                        'pix_fmt': stream.get('pix_fmt'),
                        'profile': stream.get('profile')
                    }

            logger.debug("  No video stream with HDR metadata found")
            return None

        logger.debug("ffprobe returned empty output")
        return None

    except subprocess.TimeoutExpired:
        logger.debug(f"Timeout ({timeout}s) while fetching HDR metadata")
        return None
    except json.JSONDecodeError as e:
        logger.debug(f"Failed to decode JSON from ffprobe: {e}")
        return None
    except Exception as e:
        logger.debug(f"HDR metadata extraction failed: {e}")
        return None


def _detect_hdr_format(metadata: Optional[Dict[str, str]]) -> Optional[str]:
    """
    Detect HDR format from color metadata.

    Args:
        metadata: Dictionary with color metadata from ffprobe

    Returns:
        HDR format string ('HDR10', 'HLG', 'Dolby Vision') or None for SDR
    """
    if not metadata:
        return None

    color_transfer = (metadata.get('color_transfer') or '').lower()
    color_primaries = (metadata.get('color_primaries') or '').lower()
    pix_fmt = (metadata.get('pix_fmt') or '').lower()
    profile = (metadata.get('profile') or '').lower()

    is_10bit_or_higher = '10' in pix_fmt or '12' in pix_fmt or '16' in pix_fmt
    is_bt2020 = 'bt2020' in color_primaries

    if 'dv' in profile or 'dolby' in profile:
        logger.debug(f"  Detected Dolby Vision (profile: {metadata.get('profile')})")
        return 'Dolby Vision'

    if is_bt2020 and is_10bit_or_higher and 'smpte2084' in color_transfer:
        logger.debug(f"  Detected HDR10 (transfer: {metadata.get('color_transfer')})")
        return 'HDR10'

    if is_bt2020 and is_10bit_or_higher and 'arib-std-b67' in color_transfer:
        logger.debug(f"  Detected HLG (transfer: {metadata.get('color_transfer')})")
        return 'HLG'

    logger.debug(f"  No HDR format detected (transfer: {color_transfer}, primaries: {color_primaries}, pix_fmt: {pix_fmt})")
    return None


def _snap_to_common_fps(fps: float) -> float:
    """
    Snap a given FPS reading to the closest common TV/broadcast framerate.
    """
    if not fps or fps <= 0:
        return 0
    common_values = [23.976, 24, 25, 29.97, 30, 50, 59.94, 60]
    return min(common_values, key=lambda x: abs(x - fps))


def check_ffmpeg_installed() -> bool:
    """
    Check if ffmpeg and ffprobe are installed and available.

    Returns:
        bool: True if both tools are available, False otherwise
    """
    try:
        subprocess.run(['ffmpeg', '-h'], capture_output=True, check=True, text=True)
        subprocess.run(['ffprobe', '-h'], capture_output=True, check=True, text=True)
        return True
    except FileNotFoundError:
        logger.error("ffmpeg or ffprobe not found. Please install them and ensure they are in your system's PATH.")
        return False
    except subprocess.CalledProcessError as e:
        logger.error(f"Error checking ffmpeg/ffprobe installation: {e}")
        return False


def get_stream_info(url: str, timeout: int = 30, user_agent: str = 'VLC/3.0.14') -> Tuple[Optional[Dict], Optional[Dict]]:
    """
    DEPRECATED: Use get_stream_info_and_bitrate() instead for better performance.

    Get stream information using ffprobe to extract codec, resolution, and FPS.
    """
    timeout = effective_stream_startup_buffer(url, timeout)
    logger.debug(f"Running ffprobe for URL: {url_ref(url)}")
    command = [
        'ffprobe',
        '-user_agent', user_agent,
        '-v', 'error',
        '-show_entries', 'stream=codec_name,width,height,avg_frame_rate',
        '-of', 'json',
        url
    ]

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True
        )

        if result.stdout:
            data = json.loads(result.stdout)
            streams = data.get('streams', [])
            logger.debug(f"ffprobe returned {len(streams)} streams")

            video_info = next((s for s in streams if 'width' in s), None)
            audio_info = next((s for s in streams if 'codec_name' in s and 'width' not in s), None)

            return video_info, audio_info

        logger.debug("ffprobe returned empty output")
        return None, None

    except subprocess.TimeoutExpired:
        logger.warning(f"Timeout ({timeout}s) while fetching stream info for: {url_ref(url)}")
        return None, None
    except json.JSONDecodeError as e:
        logger.warning(f"Failed to decode JSON from ffprobe for {url_ref(url)}: {scrub_urls(e)}")
        return None, None
    except Exception as e:
        logger.error(f"Stream info check failed for {url_ref(url)}: {scrub_urls(e)}")
        return None, None


def _parse_ffprobe_rate(rate: Any) -> float:
    """Parse an ffprobe frame-rate string such as 30000/1001 or 30/1."""
    if not rate:
        return 0
    try:
        rate_text = str(rate).strip()
        if '/' in rate_text:
            numerator, denominator = rate_text.split('/', 1)
            denominator_value = float(denominator)
            if denominator_value == 0:
                return 0
            return _snap_to_common_fps(float(numerator) / denominator_value)
        return _snap_to_common_fps(float(rate_text))
    except (TypeError, ValueError, ZeroDivisionError):
        return 0


def _kbps_from_ffprobe_bit_rate(bit_rate: Any) -> Optional[float]:
    """Convert ffprobe bit_rate bits/sec values to kbps."""
    try:
        if bit_rate in (None, '', 'N/A'):
            return None
        kbps = float(bit_rate) / 1000.0
        return kbps if kbps > MIN_VALID_PROGRESS_BITRATE else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    try:
        if value in (None, '', 'N/A'):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _audio_track_rank(codec: str, is_default: bool) -> int:
    """Prefer a default track, then a recognized codec. Keep ties in input order."""
    return 2 if is_default else int(codec != 'N/A')


def _ffprobe_media_fallback(
    url: str,
    *,
    timeout: int,
    user_agent: str,
    reason: str,
    preempt_check: Optional[Callable[[], bool]] = None,
) -> Optional[Dict[str, Any]]:
    """Use ffprobe as a narrow media-presence fallback after ffmpeg is inconclusive.

    This does not forgive truly offline streams: the fallback is accepted only
    when ffprobe sees a video stream with non-zero dimensions.
    """
    timeout = effective_stream_startup_buffer(url, timeout)
    command = [
        'ffprobe',
        '-user_agent', user_agent,
        '-v', 'error',
        '-show_entries',
        (
            'stream=codec_name,codec_type,width,height,avg_frame_rate,'
            'r_frame_rate,bit_rate,pix_fmt,color_space,color_primaries,'
            'color_transfer,profile,sample_rate,channels,channel_layout:stream_disposition=default:'
            'format=bit_rate'
        ),
        '-of', 'json',
        url,
    ]

    start = time.monotonic()
    try:
        result = _run_ffmpeg_with_optional_fallback(
            command,
            fallback_command=None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(5, timeout),
            text=True,
            context="ffprobe media fallback",
            preempt_check=preempt_check,
        )
    except StreamProbePreempted:
        raise
    except subprocess.TimeoutExpired:
        logger.warning("  [ffprobe fallback] Timeout while validating media presence")
        return None
    except Exception as exc:
        logger.warning(f"  [ffprobe fallback] Failed to start: {scrub_urls(exc)}")
        return None

    elapsed = time.monotonic() - start
    if result.returncode != 0 or not result.stdout:
        logger.warning(
            "  [ffprobe fallback] No usable media info returned "
            f"(exit={result.returncode})"
        )
        return None

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        logger.warning(f"  [ffprobe fallback] Invalid JSON: {exc}")
        return None

    streams = payload.get('streams') if isinstance(payload, dict) else None
    if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
        logger.warning("  [ffprobe fallback] Invalid stream list")
        return None
    video = next(
        (
            stream for stream in streams
            if stream.get('codec_type') == 'video'
            and (_safe_int(stream.get('width')) or 0) > 0
            and (_safe_int(stream.get('height')) or 0) > 0
        ),
        None,
    )
    if not video:
        logger.warning("  [ffprobe fallback] No valid video stream found")
        return None

    audio_streams = [stream for stream in streams if stream.get('codec_type') == 'audio']
    # ffprobe -v error can return partial metadata with exit code zero.
    # An untyped stream could be audio even when no codec was recognized.
    audio_present = None
    if audio_streams:
        audio_present = True
    elif not (result.stderr or '').strip() and all(
        stream.get('codec_type') in ('video', 'subtitle', 'data', 'attachment')
        for stream in streams
    ):
        audio_present = False
    audio = max(audio_streams, default=None, key=lambda track: _audio_track_rank(
        _sanitize_codec_name(track.get('codec_name')),
        isinstance(track.get('disposition'), dict) and track['disposition'].get('default') in (1, '1'),
    ))
    width = _safe_int(video.get('width')) or 0
    height = _safe_int(video.get('height')) or 0
    video_codec = _sanitize_codec_name(video.get('codec_name'))
    audio_codec = _sanitize_codec_name(audio.get('codec_name')) if audio else 'N/A'
    fps = _parse_ffprobe_rate(video.get('avg_frame_rate')) or _parse_ffprobe_rate(video.get('r_frame_rate'))
    bitrate_kbps = (
        _kbps_from_ffprobe_bit_rate(video.get('bit_rate'))
        or _kbps_from_ffprobe_bit_rate((payload.get('format') or {}).get('bit_rate'))
    )

    metadata = {
        'color_transfer': video.get('color_transfer'),
        'color_primaries': video.get('color_primaries'),
        'color_space': video.get('color_space'),
        'pix_fmt': video.get('pix_fmt'),
        'profile': video.get('profile'),
    }

    logger.info(
        "  [ffprobe fallback] Valid media after %s: %sx%s, %.2f FPS, %s/%s",
        reason,
        width,
        height,
        fps,
        video_codec,
        audio_codec,
    )
    return {
        'video_codec': video_codec,
        'audio_codec': audio_codec,
        'audio_stream_present': audio_present,
        'resolution': f"{width}x{height}",
        'fps': fps,
        'bitrate_kbps': bitrate_kbps,
        'bitrate_source': 'ffprobe_fallback' if bitrate_kbps is not None else 'ffprobe_media_fallback_no_bitrate',
        'hdr_format': _detect_hdr_format(metadata),
        'pixel_format': video.get('pix_fmt'),
        'audio_sample_rate': _safe_int(audio.get('sample_rate')) if audio else None,
        'audio_channels': _safe_int(audio.get('channels')) if audio else None,
        'channel_layout': audio.get('channel_layout') if audio else None,
        'audio_bitrate': _safe_int(_kbps_from_ffprobe_bit_rate(audio.get('bit_rate'))) if audio else None,
        'status': 'OK',
        'ffprobe_fallback_ran': True,
        'ffprobe_fallback_reason': reason,
        'ffprobe_fallback_elapsed_time': elapsed,
    }


def _visual_probe_default_result(
    *,
    visual_duration: int,
    requested_duration: int,
    blank_check_enabled: bool,
    freeze_check_enabled: bool,
) -> Dict[str, Any]:
    duration_adjusted = visual_duration > requested_duration
    return {
        'visual_probe_ran': bool(blank_check_enabled or freeze_check_enabled),
        'visual_probe_completed': False,
        'visual_probe_incomplete': False,
        'visual_probe_incomplete_reason': 'none',
        'visual_probe_requested_duration_seconds': requested_duration,
        'visual_probe_minimum_duration_seconds': visual_duration,
        'visual_probe_duration_seconds': visual_duration,
        'visual_probe_duration_adjusted': duration_adjusted,
        'visual_probe_duration_adjustment_reason': (
            'detector_minimum_window' if duration_adjusted else 'none'
        ),
        'visual_probe_elapsed_time': None,
        'blank_probe_ran': bool(blank_check_enabled),
        'blank_detected': False,
        'blank_duration_secs': None,
        'blank_ratio': None,
        'blank_segments': [],
        'freeze_probe_ran': bool(freeze_check_enabled),
        'freeze_detected': False,
        'freeze_duration_secs': None,
        'freeze_ratio': None,
        'freeze_segments': [],
    }


def _mark_visual_probe_incomplete(
    result: Dict[str, Any],
    *,
    reason: str,
    elapsed: Optional[float] = None,
) -> Dict[str, Any]:
    result['visual_probe_incomplete'] = True
    result['visual_probe_incomplete_reason'] = reason
    result['blank_detected'] = False
    result['freeze_detected'] = False
    if elapsed is not None:
        result['visual_probe_elapsed_time'] = elapsed
    result['measurement_incomplete'] = True
    result['measurement_incomplete_reason'] = f'visual_probe_{reason}'
    result['measurement_incomplete_context'] = {
        'reason': reason,
        'visual_probe_requested_duration_seconds': result.get(
            'visual_probe_requested_duration_seconds'
        ),
        'visual_probe_minimum_duration_seconds': result.get(
            'visual_probe_minimum_duration_seconds'
        ),
        'visual_probe_duration_seconds': result.get('visual_probe_duration_seconds'),
        'visual_probe_duration_adjusted': result.get('visual_probe_duration_adjusted'),
        'visual_probe_duration_adjustment_reason': result.get(
            'visual_probe_duration_adjustment_reason'
        ),
        'visual_probe_elapsed_time': result.get('visual_probe_elapsed_time'),
        'blank_probe_ran': result.get('blank_probe_ran'),
        'freeze_probe_ran': result.get('freeze_probe_ran'),
    }
    return result


def _run_visual_detection_probe(
    url: str,
    *,
    duration: int,
    timeout: int,
    user_agent: str,
    stream_startup_buffer: int,
    blank_check_enabled: bool,
    blank_check_min_duration: float,
    blank_check_pixel_threshold: float,
    blank_check_ratio_threshold: float,
    freeze_check_enabled: bool,
    freeze_check_min_duration: float,
    freeze_check_noise_threshold: float,
    freeze_check_ratio_threshold: float,
    hardware_acceleration: Optional[Dict[str, Any]],
    preempt_check: Optional[Callable[[], bool]],
) -> Dict[str, Any]:
    """Run expensive visual filters separately from the cheap bitrate probe."""
    stream_startup_buffer = effective_stream_startup_buffer(url, stream_startup_buffer)
    visual_duration = _visual_probe_duration(
        duration=duration,
        blank_check_enabled=blank_check_enabled,
        blank_check_min_duration=blank_check_min_duration,
        freeze_check_enabled=freeze_check_enabled,
        freeze_check_min_duration=freeze_check_min_duration,
    )
    requested_duration = max(1, int(math.ceil(float(duration or 0))))
    result_data = _visual_probe_default_result(
        visual_duration=visual_duration,
        requested_duration=requested_duration,
        blank_check_enabled=blank_check_enabled,
        freeze_check_enabled=freeze_check_enabled,
    )

    video_filters = []
    if blank_check_enabled:
        video_filters.append(
            f'blackdetect=d={float(blank_check_min_duration):g}:'
            f'pix_th={float(blank_check_pixel_threshold):g}'
        )
    if freeze_check_enabled:
        video_filters.append(
            f'freezedetect=n={float(freeze_check_noise_threshold):g}:'
            f'd={float(freeze_check_min_duration):g}'
        )
    if not video_filters:
        return result_data

    extra_args = _get_ffmpeg_extra_args()
    hwaccel_config = _resolve_ffmpeg_hwaccel_config(hardware_acceleration)
    hwaccel_args = _get_ffmpeg_hwaccel_args(hwaccel_config)
    command = [
        'ffmpeg', '-re', '-v', 'info', '-stats',
        '-user_agent', user_agent,
    ] + hwaccel_args + extra_args + [
        '-i', url, '-t', str(visual_duration),
        '-map', '0:v:0?', '-an', '-sn',
        '-vf', ','.join(video_filters),
        '-f', 'null', os.devnull,
    ]
    fallback_command = None
    if hwaccel_args and hwaccel_config.get('allow_fallback', True):
        fallback_command = [
            'ffmpeg', '-re', '-v', 'info', '-stats',
            '-user_agent', user_agent,
        ] + extra_args + [
            '-i', url, '-t', str(visual_duration),
            '-map', '0:v:0?', '-an', '-sn',
            '-vf', ','.join(video_filters),
            '-f', 'null', os.devnull,
        ]

    _log_ffmpeg_hwaccel_request(
        "visual stream analysis",
        hwaccel_config,
        hwaccel_args,
        decode_filters=True,
    )

    visual_timeout = timeout + visual_duration + stream_startup_buffer
    try:
        start = time.monotonic()
        visual_slot_acquired = False
        try:
            _acquire_semaphore_with_preemption(
                _VISUAL_PROBE_SEMAPHORE,
                preempt_check,
            )
            visual_slot_acquired = True
            visual_result = _run_ffmpeg_with_optional_fallback(
                command,
                fallback_command=fallback_command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=visual_timeout,
                text=True,
                context="visual stream analysis",
                preempt_check=preempt_check,
            )
        finally:
            if visual_slot_acquired:
                _VISUAL_PROBE_SEMAPHORE.release()
        elapsed = time.monotonic() - start
        result_data['visual_probe_elapsed_time'] = elapsed
        result_data['visual_probe_completed'] = visual_result.returncode == 0

        # A real probe sets an explicit bool. Generic result mocks may produce
        # a truthy child Mock for any missing attribute; only True means the
        # bounded reader actually lost detector evidence.
        if getattr(visual_result, 'stderr_capture_incomplete', False) is True:
            return _mark_visual_probe_incomplete(
                result_data,
                reason='stderr_capture_incomplete',
                elapsed=elapsed,
            )

        output = visual_result.stderr or ''
        if blank_check_enabled:
            result_data.update(_parse_blank_detection(
                output,
                duration=visual_duration,
                blank_ratio_threshold=float(blank_check_ratio_threshold),
            ))
            if result_data.get('blank_detected'):
                logger.warning(
                    "  [blank-detect] Blank screen detected "
                    f"({result_data['blank_duration_secs']:.1f}s/"
                    f"{visual_duration}s, ratio={result_data['blank_ratio']:.2f})"
                )
        if freeze_check_enabled:
            result_data.update(_parse_freeze_detection(
                output,
                duration=visual_duration,
                freeze_ratio_threshold=float(freeze_check_ratio_threshold),
            ))
            if result_data.get('freeze_detected'):
                logger.warning(
                    "  [freeze-detect] Frozen picture detected "
                    f"({result_data['freeze_duration_secs']:.1f}s/"
                    f"{visual_duration}s, ratio={result_data['freeze_ratio']:.2f})"
                )

        if visual_result.returncode != 0:
            return _mark_visual_probe_incomplete(
                result_data,
                reason=f'exit_{visual_result.returncode}',
                elapsed=elapsed,
            )
        return result_data
    except subprocess.TimeoutExpired:
        logger.warning(
            "Visual blank/freeze probe timed out after %ss; keeping bitrate "
            "measurement and marking visual detection incomplete",
            visual_timeout,
        )
        return _mark_visual_probe_incomplete(
            result_data,
            reason='timeout',
            elapsed=float(visual_timeout),
        )
    except StreamProbePreempted:
        logger.info("Visual blank/freeze probe preempted because viewer capacity is needed")
        result_data['preempted'] = True
        result_data['preempt_reason'] = 'viewer_preempted'
        return _mark_visual_probe_incomplete(
            result_data,
            reason='preempted',
        )
    except Exception as exc:
        logger.warning(f"Visual blank/freeze probe failed: {scrub_urls(exc)}")
        return _mark_visual_probe_incomplete(
            result_data,
            reason=type(exc).__name__,
        )


def get_stream_info_and_bitrate(
    url: str,
    duration: int = 30,
    timeout: int = 30,
    user_agent: str = 'VLC/3.0.14',
    stream_startup_buffer: int = 10,
    blank_check_enabled: bool = False,
    blank_check_min_duration: float = 2.0,
    blank_check_pixel_threshold: float = 0.10,
    blank_check_ratio_threshold: float = 0.80,
    freeze_check_enabled: bool = False,
    freeze_check_min_duration: float = 5.0,
    freeze_check_noise_threshold: float = 0.001,
    freeze_check_ratio_threshold: float = 0.80,
    hardware_acceleration: Optional[Dict[str, Any]] = None,
    preempt_check: Optional[Callable[[], bool]] = None,
    silence_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Get complete stream information using ffmpeg.

    Uses ffmpeg flags:
        -v info   : preserves Input#/Stream# lines for codec+resolution parsing
        -stats    : forces the progress/stats line to stderr through a pipe
        -re       : reads at native frame rate (real-time pacing)

    Bitrate is taken exclusively from ffmpeg's progress/stats line, exactly
    mirroring Dispatcharr's stream_manager._parse_ffmpeg_stats().

    Args:
        url: Stream URL to analyze (will be validated and sanitized)
        duration: Duration in seconds to analyze the stream
        timeout: Base timeout in seconds (actual timeout includes duration + overhead)
        user_agent: User agent string to use for HTTP requests
        stream_startup_buffer: Buffer in seconds for stream startup (default: 10s)
        blank_check_enabled: Run a separate ffmpeg blackdetect visual probe
        blank_check_min_duration: Minimum continuous black duration in seconds
        blank_check_pixel_threshold: blackdetect pixel threshold
        blank_check_ratio_threshold: Probe-window ratio required to flag blank
        freeze_check_enabled: Run a separate ffmpeg freezedetect visual probe
        freeze_check_min_duration: Minimum continuous frozen duration in seconds
        freeze_check_noise_threshold: freezedetect noise threshold
        freeze_check_ratio_threshold: Probe-window ratio required to flag frozen
        hardware_acceleration: Optional ffmpeg hwaccel config; CPU remains default
        preempt_check: Optional callback returning True when the probe should abort
        silence_config: Optional stream_checking settings for silence and audio health

    Returns:
        Dictionary containing:
        - video_codec, audio_codec, resolution, fps, bitrate_kbps
        - audio_stream_present: True if listed, False if absent, None if inconclusive
        - hdr_format, pixel_format, audio_sample_rate, audio_channels
        - channel_layout, audio_bitrate, status, elapsed_time
        - blank_probe_ran, blank_detected, blank_duration_secs, blank_ratio
        - freeze_probe_ran, freeze_detected, freeze_duration_secs, freeze_ratio
    """
    silence = SilenceProbe.from_settings(silence_config, duration)
    silence_data = unknown_audio(silence_config, duration)

    # Validate and sanitize URL to prevent command injection
    if not url or not isinstance(url, str):
        logger.error("Invalid URL: must be a non-empty string")
        return {
            **silence_data,
            'video_codec': 'N/A', 'audio_codec': 'N/A', 'resolution': '0x0',
            'fps': 0, 'bitrate_kbps': None, 'hdr_format': None,
            'pixel_format': None, 'audio_sample_rate': None,
            'audio_channels': None, 'channel_layout': None,
            'audio_bitrate': None, 'status': 'Error', 'elapsed_time': 0,
            'blank_probe_ran': False, 'blank_detected': False,
            'blank_duration_secs': None, 'blank_ratio': None,
            'blank_segments': [],
            'freeze_probe_ran': False, 'freeze_detected': False,
            'freeze_duration_secs': None, 'freeze_ratio': None,
            'freeze_segments': [],
            'bitrate_source': None,
        }

    if not has_supported_stream_protocol(url):
        logger.error("Unsupported stream URL protocol: %s", url_ref(url))
        return {
            **silence_data,
            'video_codec': 'N/A', 'audio_codec': 'N/A', 'resolution': '0x0',
            'fps': 0, 'bitrate_kbps': None, 'hdr_format': None,
            'pixel_format': None, 'audio_sample_rate': None,
            'audio_channels': None, 'channel_layout': None,
            'audio_bitrate': None, 'status': 'Error', 'elapsed_time': 0,
            'blank_probe_ran': False, 'blank_detected': False,
            'blank_duration_secs': None, 'blank_ratio': None,
            'blank_segments': [],
            'freeze_probe_ran': False, 'freeze_detected': False,
            'freeze_duration_secs': None, 'freeze_ratio': None,
            'freeze_segments': [],
            'bitrate_source': None,
        }

    stream_startup_buffer = effective_stream_startup_buffer(url, stream_startup_buffer)
    logger.debug(f"Analyzing stream with ffmpeg for {duration}s: {url_ref(url)}")

    extra_args = _get_ffmpeg_extra_args()
    hwaccel_config = _resolve_ffmpeg_hwaccel_config(hardware_acceleration)
    hwaccel_args = _get_ffmpeg_hwaccel_args(hwaccel_config)

    # Flag rationale:
    #   -re      : read at native frame rate so bitrate reflects real playback
    #   -v info  : minimum verbosity that still emits Input#/Stream# lines
    #              (-v warning and below suppress them entirely)
    #   -stats   : force the "frame= fps= bitrate= speed=" progress line to
    #              stderr even when stderr is a pipe, not a TTY
    # Remux to MPEG-TS on stdout rather than discarding with -f null.
    # This gives ffmpeg a real continuous output pipeline — identical to
    # how Dispatcharr's proxy operates — so the frame=/fps=/bitrate=/speed=
    # stats line fires reliably for all stream types including HLS.
    #
    # With -f null, ffmpeg discards output internally and loses the timing
    # baseline needed to calculate bitrate across HLS segment boundaries.
    # Writing real MPEG-TS to stdout (pipe:1) and draining it via
    # subprocess.DEVNULL means ffmpeg measures a genuine real-time output
    # pipeline — the same condition Dispatcharr's proxy creates naturally.
    #
    # -c copy: remux only, no decode/encode — negligible CPU overhead.
    command = [
        'ffmpeg', '-re', '-v', 'info', '-stats',
        '-user_agent', user_agent,
    ] + hwaccel_args + extra_args + [
        '-i', url, '-t', str(duration),
        '-c', 'copy', '-f', 'mpegts', 'pipe:1'
    ]
    fallback_command = None
    if hwaccel_args and hwaccel_config.get('allow_fallback', True):
        fallback_command = [
            'ffmpeg', '-re', '-v', 'info', '-stats',
            '-user_agent', user_agent,
        ] + extra_args + [
            '-i', url, '-t', str(duration),
            '-c', 'copy', '-f', 'mpegts', 'pipe:1'
        ]

    _log_ffmpeg_hwaccel_request(
        "stream analysis",
        hwaccel_config,
        hwaccel_args,
        decode_filters=False,
    )

    # Total subprocess timeout: analysis window + startup and completion headroom.
    actual_timeout = _stream_analysis_timeout(timeout, duration, stream_startup_buffer)

    result_data = {
        **silence_data,
        'video_codec': 'N/A', 'audio_codec': 'N/A', 'audio_stream_present': None,
        'resolution': '0x0',
        'fps': 0, 'bitrate_kbps': None, 'hdr_format': None,
        'pixel_format': None, 'audio_sample_rate': None,
        'audio_channels': None, 'channel_layout': None,
        'audio_bitrate': None, 'status': 'OK', 'elapsed_time': 0,
        'timeout_seconds': actual_timeout,
        'operation_timeout_seconds': timeout,
        'ffmpeg_duration_seconds': duration,
        'startup_buffer_seconds': stream_startup_buffer,
        'completion_headroom_seconds': STREAM_ANALYSIS_COMPLETION_HEADROOM_SECONDS,
        'blank_probe_ran': False, 'blank_detected': False,
        'blank_duration_secs': None, 'blank_ratio': None,
        'blank_segments': [],
        'freeze_probe_ran': False, 'freeze_detected': False,
        'freeze_duration_secs': None, 'freeze_ratio': None,
        'freeze_segments': [],
        'visual_probe_ran': False,
        'visual_probe_completed': False,
        'visual_probe_incomplete': False,
        'visual_probe_incomplete_reason': 'none',
        'visual_probe_requested_duration_seconds': None,
        'visual_probe_minimum_duration_seconds': None,
        'visual_probe_duration_seconds': None,
        'visual_probe_duration_adjusted': False,
        'visual_probe_duration_adjustment_reason': 'none',
        'visual_probe_elapsed_time': None,
        'measurement_incomplete': False,
        'measurement_incomplete_reason': 'none',
        'measurement_incomplete_context': {},
        'preempted': False, 'preempt_reason': None,
        'bitrate_source': None,
        'ffprobe_fallback_ran': False,
        'ffprobe_fallback_reason': None,
        'ffprobe_fallback_elapsed_time': None,
    }

    def apply_visual_probe() -> None:
        if not (blank_check_enabled or freeze_check_enabled):
            return
        visual_result = _run_visual_detection_probe(
            url,
            duration=duration,
            timeout=timeout,
            user_agent=user_agent,
            stream_startup_buffer=stream_startup_buffer,
            blank_check_enabled=blank_check_enabled,
            blank_check_min_duration=blank_check_min_duration,
            blank_check_pixel_threshold=blank_check_pixel_threshold,
            blank_check_ratio_threshold=blank_check_ratio_threshold,
            freeze_check_enabled=freeze_check_enabled,
            freeze_check_min_duration=freeze_check_min_duration,
            freeze_check_noise_threshold=freeze_check_noise_threshold,
            freeze_check_ratio_threshold=freeze_check_ratio_threshold,
            hardware_acceleration=hardware_acceleration,
            preempt_check=preempt_check,
        )
        result_data.update(visual_result)

    def run_analysis(extra_output):
        return _run_ffmpeg_with_optional_fallback(
            command + extra_output,
            fallback_command=fallback_command + extra_output if fallback_command else None,
            stdout=subprocess.DEVNULL,  # OS drains stdout so ffmpeg never blocks
            stderr=subprocess.PIPE,
            timeout=actual_timeout,
            text=True,
            context="stream analysis",
            preempt_check=preempt_check,
        )

    try:
        start = time.monotonic()
        result = run_analysis(silence.output_args() if silence else [])
        if silence and result.returncode != 0 and audio_filter_failed(result.stderr or ''):
            # A decoder/filter unavailable in this FFmpeg build must not turn
            # an otherwise healthy stream into an offline result.
            logger.warning("Audio filter failed; retrying the basis probe without audio filters")
            silence = None
            result_data.update(unknown_audio(silence_config, duration, 'filter_error', ran=True))
            start = time.monotonic()
            result = run_analysis([])
        elapsed = time.monotonic() - start
        result_data['elapsed_time'] = elapsed

        output = result.stderr
        progress_bitrate = None
        last_stats_line = None  # keeps updating; final line is the most stable average
        last_media_time = 0.0
        media_progress_times = []
        result_data['ffmpeg_exit_code'] = result.returncode
        result_data['ffmpeg_error_detected'] = bool(re.search(
            r'Input/output error|Connection reset by peer|Connection timed out|'
            r'Error opening input|Error during demuxing|Server returned [45]\d\d',
            output or '', re.IGNORECASE,
        ))

        # Track Input vs Output sections so we only parse input stream codecs,
        # not decoded output formats (e.g. pcm_s16le instead of aac)
        in_input_section = False
        # Whether the input header listed any video / audio stream. Used to
        # record audio presence explicitly instead of inferring it from a
        # missing codec name.
        input_video_seen = False
        input_audio_seen = False
        selected_audio_rank = -1

        for line in output.splitlines():
            progress_time = _parse_ffmpeg_progress_time(line)
            if progress_time is not None:
                last_media_time = max(last_media_time, progress_time)
                media_progress_times.append(progress_time)

            # ── Section tracking ─────────────────────────────────────────────
            if 'Input #' in line:
                in_input_section = True
                logger.debug(f"  Entered Input section: {line.strip()}")
                continue

            if 'Output #' in line:
                in_input_section = False
                logger.debug(f"  Entered Output section (skipping stream parsing): {line.strip()}")
                continue

            # ── Video stream info (codec, resolution, header FPS, HDR) ───────
            if in_input_section and 'Stream #' in line and 'Video:' in line:
                input_video_seen = True
                try:
                    video_codec = _extract_codec_from_line(line, 'Video')
                    if video_codec:
                        video_codec = _sanitize_codec_name(video_codec)
                        if video_codec != 'N/A':
                            result_data['video_codec'] = video_codec
                            logger.debug(f"  Video codec: {result_data['video_codec']}")

                    res_match = re.search(r'(\d{2,5})x(\d{2,5})', line)
                    if res_match:
                        width, height = res_match.groups()
                        result_data['resolution'] = f"{width}x{height}"
                        logger.debug(f"  Resolution: {result_data['resolution']}")

                    fps_match = re.search(r'(\d+\.?\d*)\s*fps', line)
                    if fps_match:
                        result_data['fps'] = round(float(fps_match.group(1)), 0)
                        logger.debug(f"  Header FPS: {result_data['fps']}")

                    if not result_data['hdr_format']:
                        color_match = re.search(
                            r'(yuv\w+?p?\d{1,2}le)[^,]*,\s*([^,)]+)',
                            line, re.IGNORECASE
                        )
                        if color_match:
                            pix_fmt = color_match.group(1).lower()
                            color_info = color_match.group(2).lower()

                            pix_fmt_match = re.search(
                                r'Video:\s*[a-zA-Z0-9_-]+\s*(?:\([^)]+\))?\s*,\s*([a-zA-Z0-9_-]+)', line
                            )
                            if pix_fmt_match:
                                result_data['pixel_format'] = pix_fmt_match.group(1).lower()
                                logger.debug(f"  Pixel format: {result_data['pixel_format']}")

                            color_parts = color_info.replace('tv,', '').strip().split('/')
                            color_primaries = None
                            color_transfer = None
                            for part in color_parts:
                                part = part.strip()
                                if 'bt2020' in part and not color_primaries:
                                    color_primaries = 'bt2020'
                                elif 'smpte2084' in part or 'arib-std-b67' in part:
                                    color_transfer = part

                            is_10bit = '10' in pix_fmt or '12' in pix_fmt or '16' in pix_fmt
                            if color_primaries == 'bt2020' and is_10bit:
                                if color_transfer and 'smpte2084' in color_transfer:
                                    result_data['hdr_format'] = 'HDR10'
                                    logger.debug(f"  HDR format: HDR10")
                                elif color_transfer and 'arib-std-b67' in color_transfer:
                                    result_data['hdr_format'] = 'HLG'
                                    logger.debug(f"  HDR format: HLG")
                except (ValueError, AttributeError) as e:
                    logger.debug(f"  Error parsing video stream line: {e}")

            # ── Audio stream info ─────────────────────────────────────────────
            if in_input_section and 'Stream #' in line and 'Audio:' in line:
                input_audio_seen = True
                try:
                    codec_line = line.replace('(default)', '')
                    audio_codec = _sanitize_codec_name(_extract_codec_from_line(codec_line, 'Audio'))
                    rank = _audio_track_rank(audio_codec, '(default)' in line)
                    if rank <= selected_audio_rank:
                        continue
                    selected_audio_rank = rank
                    # Never mix one track's codec with another track's layout.
                    result_data.update(audio_codec=audio_codec, audio_sample_rate=None,
                                       audio_channels=None, channel_layout=None, audio_bitrate=None)
                    logger.debug("  Audio codec: %s", audio_codec)

                    sample_rate_match = re.search(r'(\d+)\s*Hz', line)
                    if sample_rate_match:
                        result_data['audio_sample_rate'] = int(sample_rate_match.group(1))
                        logger.debug(f"  Audio sample rate: {result_data['audio_sample_rate']} Hz")

                    channel_match = re.search(r'Hz,\s*([a-zA-Z0-9_.()]+)', line)
                    if channel_match:
                        layout = channel_match.group(1).lower()
                        result_data['channel_layout'] = layout
                        logger.debug(f"  Audio channel layout: {layout}")

                        layout_to_channels = {
                            'mono': 1, 'stereo': 2, '2.0': 2, '1.0': 1,
                            '5.1': 6, '5.1(side)': 6, '7.1': 8,
                            '7.1(wide)': 8, 'quad': 4, '2.1': 3, '4.0': 4
                        }
                        result_data['audio_channels'] = layout_to_channels.get(layout)
                        if result_data['audio_channels']:
                            logger.debug(f"  Audio channels: {result_data['audio_channels']}")

                    audio_bitrate_match = re.search(r'(\d+)\s*kb/s', line)
                    if audio_bitrate_match:
                        result_data['audio_bitrate'] = int(audio_bitrate_match.group(1))
                        logger.debug(f"  Audio bitrate: {result_data['audio_bitrate']} kbps")
                except (ValueError, AttributeError) as e:
                    logger.debug(f"  Error parsing audio stream line: {e}")

            # ── Bitrate + actual FPS from ffmpeg progress/stats line ──────────
            #
            # Sole bitrate source — mirrors Dispatcharr stream_manager exactly.
            # ffmpeg emits this line roughly every 0.5 s during analysis:
            #
            #   frame= 1234 fps= 30 q=28.0 size=2048kB time=00:00:41.33 bitrate= 406.1kbits/s speed=1.02x
            #
            # Unit conversion (Dispatcharr parity):
            #   kbits/s  -> already kbps         (most streams)
            #   Mbits/s  -> x 1000               (4K / high-bitrate streams)
            #   Gbits/s  -> x 1 000 000          (theoretical)
            #   bits/s   -> / 1000               (very low-bitrate streams)
            #
            # Actual source FPS = ffmpeg_fps / speed.
            # The stats line fps= is the encode FPS; dividing by playback speed
            # recovers the true source framerate (Dispatcharr parity).
            if 'bitrate=' in line and 'bits/s' in line:

                # Log every stats line at DEBUG — visible only when debugging
                logger.debug(f"  [ffmpeg stats] {line.strip()}")
                last_stats_line = line.strip()

                try:
                    bitrate_match = re.search(
                        r'bitrate=\s*([0-9]+(?:\.[0-9]+)?)\s*([kmg]?)bits/s',
                        line, re.IGNORECASE
                    )
                    if bitrate_match:
                        bitrate_value = float(bitrate_match.group(1))
                        unit = bitrate_match.group(2).lower()
                        if unit == 'm':
                            bitrate_value *= 1000        # Mbits/s -> kbps
                        elif unit == 'g':
                            bitrate_value *= 1_000_000   # Gbits/s -> kbps
                        elif unit == '':
                            bitrate_value /= 1000        # bits/s  -> kbps
                        # 'k' or no prefix: already kbps
                        if bitrate_value > MIN_VALID_PROGRESS_BITRATE:
                            progress_bitrate = bitrate_value
                            logger.debug(f"  Parsed bitrate: {progress_bitrate:.2f} kbps")

                    # Actual source FPS from same line (Dispatcharr parity)
                    fps_stats_match = re.search(r'fps=\s*([0-9.]+)', line)
                    speed_match = re.search(r'speed=\s*([0-9.]+)x?', line)
                    if fps_stats_match and speed_match:
                        ffmpeg_fps = float(fps_stats_match.group(1))
                        ffmpeg_speed = float(speed_match.group(1))
                        if ffmpeg_speed > 0:
                            actual_fps = _snap_to_common_fps(ffmpeg_fps / ffmpeg_speed)
                            if actual_fps > 0:
                                result_data['fps'] = actual_fps

                except (ValueError, AttributeError):
                    pass

        # Audio presence is only known when ffmpeg printed the input streams.
        # "No audio seen" is only trusted from a clean, complete run: a
        # truncated stderr capture can drop later stream lines, and a probe
        # that failed while opening may not have listed every stream yet.
        if input_audio_seen:
            result_data['audio_stream_present'] = True
        elif (
            input_video_seen
            and (not in_input_section or media_progress_times)
            and result.returncode == 0
            and not result_data['ffmpeg_error_detected']
            and getattr(result, 'stderr_capture_incomplete', False) is not True
            and not re.search(
                r'Stream #[^\r\n]*: Unknown:|Could not find codec parameters for stream|'
                r'Packet corrupt|error while decoding|Invalid data found when processing input',
                output, re.IGNORECASE,
            )
        ):
            result_data['audio_stream_present'] = False

        # ── Post-loop: commit final (most stable) bitrate reading ─────────────
        if progress_bitrate is not None:
            result_data['bitrate_kbps'] = progress_bitrate
            result_data['bitrate_source'] = 'ffmpeg_progress'
            if last_stats_line:
                logger.debug(
                    f"  [ffmpeg final] {last_stats_line} "
                    f"-> bitrate={progress_bitrate:.2f} kbps  fps={result_data['fps']}"
                )

        # ── Warn clearly when no stats line was produced ──────────────────────
        expected_min_time = duration * EARLY_EXIT_THRESHOLD
        exited_early = elapsed < expected_min_time
        if result_data['bitrate_kbps'] is None:
            bytes_fallback_bitrate = _estimate_bitrate_from_ffmpeg_bytes_read(
                output,
                duration=duration,
                elapsed=elapsed,
                media_time=last_media_time,
            )
            if bytes_fallback_bitrate is not None and result.returncode == 0:
                result_data['bitrate_kbps'] = bytes_fallback_bitrate
                result_data['bitrate_source'] = 'ffmpeg_bytes_read_fallback'
                logger.info(
                    "  [ffmpeg fallback] Estimated bitrate from bytes read: "
                    f"{bytes_fallback_bitrate:.2f} kbps"
                )

        if result_data['bitrate_kbps'] is None:
            logger.warning(
                f"  [!] No bitrate detected — ffmpeg produced no valid stats lines "
                f"(elapsed={elapsed:.2f}s, expected ~{duration}s). "
                f"Measurement is incomplete and should be rechecked before scoring."
            )
            if exited_early or result.returncode != 0:
                if result.returncode != 0:
                    logger.warning(f"  [!] ffmpeg exited with code {result.returncode}")
                else:
                    logger.warning(f"  [!] ffmpeg completed in {elapsed:.2f}s (expected ~{duration}s)")

                error_patterns = [
                    "Connection refused", "Connection timed out", "Invalid data found",
                    "Server returned", "404 Not Found", "403 Forbidden", "401 Unauthorized",
                    "No route to host", "could not find codec", "Protocol not found",
                    "Error opening input", "Operation timed out", "I/O error",
                    "HTTP error", "SSL", "TLS", "Certificate"
                ]
                _log_ffmpeg_errors(output, logger, error_patterns)

        result_data['probe_media_seconds'] = media_window_seconds(media_progress_times, duration)
        if result.returncode != 0 or result_data['ffmpeg_error_detected']:
            result_data['status'] = 'Error'
        apply_visual_probe()
        if silence:
            try:
                result_data.update(silence.measure(
                    output,
                    audio_present=result_data['audio_stream_present'],
                    incomplete=(
                        result_data['status'] != 'OK' or result_data['bitrate_kbps'] is None
                        or result_data['preempted'] or result_data['measurement_incomplete']
                        or getattr(result, 'stderr_capture_incomplete', False) is True
                    ),
                ))
            except (ArithmeticError, TypeError, ValueError) as exc:
                # Unsupported log formats must not invalidate the basis probe.
                logger.warning("Cannot interpret FFmpeg audio measurements (%s)", type(exc).__name__)

        logger.debug(f"  Analysis completed in {elapsed:.2f}s")

    except subprocess.TimeoutExpired:
        logger.warning(f"Timeout ({actual_timeout}s) while analyzing stream")
        try:
            fallback = _ffprobe_media_fallback(
                url,
                timeout=min(max(timeout, 10), 20),
                user_agent=user_agent,
                reason='ffmpeg_timeout',
                preempt_check=preempt_check,
            )
        except StreamProbePreempted:
            logger.info(
                "FFprobe media fallback preempted because viewer capacity is needed"
            )
            result_data['status'] = "PREEMPTED"
            result_data['preempted'] = True
            result_data['preempt_reason'] = 'viewer_preempted'
            result_data['elapsed_time'] = time.monotonic() - start if 'start' in locals() else 0
            return result_data
        if fallback:
            result_data.update(fallback)
            result_data['elapsed_time'] = actual_timeout + float(
                fallback.get('ffprobe_fallback_elapsed_time') or 0.0
            )
            apply_visual_probe()
        else:
            result_data['status'] = "Timeout"
            result_data['elapsed_time'] = actual_timeout
    except StreamProbePreempted:
        logger.info("Stream analysis preempted because viewer capacity is needed")
        result_data['status'] = "PREEMPTED"
        result_data['preempted'] = True
        result_data['preempt_reason'] = 'viewer_preempted'
        result_data['elapsed_time'] = time.monotonic() - start if 'start' in locals() else 0
    except Exception as e:
        logger.error(f"Stream analysis failed: {e}")
        result_data['status'] = "Error"
        result_data['elapsed_time'] = 0

    return result_data


def get_stream_bitrate(
    url: str,
    duration: int = 30,
    timeout: int = 30,
    user_agent: str = 'VLC/3.0.14',
    stream_startup_buffer: int = 10,
    hardware_acceleration: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[float], str, float]:
    """
    Get stream bitrate using ffmpeg.

    Bitrate is read exclusively from ffmpeg's progress/stats line, mirroring
    Dispatcharr's stream_manager._parse_ffmpeg_stats() approach.

    Args:
        url: Stream URL to analyze
        duration: Duration in seconds to analyze the stream
        timeout: Base timeout in seconds (actual timeout includes duration + overhead)
        user_agent: User agent string to use for HTTP requests
        stream_startup_buffer: Buffer in seconds for stream startup (default: 10s)
        hardware_acceleration: Optional ffmpeg hwaccel config; CPU remains default

    Returns:
        Tuple of (bitrate_kbps, status, elapsed_time)
        bitrate_kbps: Bitrate in kilobits per second, or None if stream is dead
        status: "OK", "Timeout", or "Error"
        elapsed_time: Time taken for the operation
    """
    stream_startup_buffer = effective_stream_startup_buffer(url, stream_startup_buffer)
    logger.debug(f"Analyzing bitrate for {duration}s...")
    extra_args = _get_ffmpeg_extra_args()
    hwaccel_config = _resolve_ffmpeg_hwaccel_config(hardware_acceleration)
    hwaccel_args = _get_ffmpeg_hwaccel_args(hwaccel_config)
    command = [
        'ffmpeg', '-re', '-v', 'info', '-stats',
        '-user_agent', user_agent,
    ] + hwaccel_args + extra_args + [
        '-i', url, '-t', str(duration),
        '-c', 'copy', '-f', 'mpegts', 'pipe:1'
    ]
    fallback_command = None
    if hwaccel_args and hwaccel_config.get('allow_fallback', True):
        fallback_command = [
            'ffmpeg', '-re', '-v', 'info', '-stats',
            '-user_agent', user_agent,
        ] + extra_args + [
            '-i', url, '-t', str(duration),
            '-c', 'copy', '-f', 'mpegts', 'pipe:1'
        ]

    _log_ffmpeg_hwaccel_request(
        "bitrate analysis",
        hwaccel_config,
        hwaccel_args,
        decode_filters=False,
    )

    bitrate = None
    status = "OK"
    actual_timeout = _stream_analysis_timeout(timeout, duration, stream_startup_buffer)

    try:
        start = time.monotonic()
        result = _run_ffmpeg_with_optional_fallback(
            command,
            fallback_command=fallback_command,
            stdout=subprocess.DEVNULL,  # OS drains stdout so ffmpeg never blocks
            stderr=subprocess.PIPE,
            timeout=actual_timeout,
            text=True,
            context="bitrate analysis",
        )
        elapsed = time.monotonic() - start
        output = result.stderr
        progress_bitrate = None
        last_stats_line = None
        last_media_time = 0.0

        for line in output.splitlines():
            progress_time = _parse_ffmpeg_progress_time(line)
            if progress_time is not None:
                last_media_time = max(last_media_time, progress_time)
            if 'bitrate=' in line and 'bits/s' in line:
                logger.debug(f"  [ffmpeg stats] {line.strip()}")
                last_stats_line = line.strip()
                try:
                    bitrate_match = re.search(
                        r'bitrate=\s*([0-9]+(?:\.[0-9]+)?)\s*([kmg]?)bits/s',
                        line, re.IGNORECASE
                    )
                    if bitrate_match:
                        bitrate_value = float(bitrate_match.group(1))
                        unit = bitrate_match.group(2).lower()
                        if unit == 'm':
                            bitrate_value *= 1000
                        elif unit == 'g':
                            bitrate_value *= 1_000_000
                        elif unit == '':
                            bitrate_value /= 1000
                        if bitrate_value > MIN_VALID_PROGRESS_BITRATE:
                            progress_bitrate = bitrate_value
                except (ValueError, AttributeError):
                    pass

        if progress_bitrate is not None:
            bitrate = progress_bitrate
            if last_stats_line:
                logger.debug(
                    f"  [ffmpeg final] {last_stats_line} "
                    f"-> bitrate={bitrate:.2f} kbps"
                )

        expected_min_time = duration * EARLY_EXIT_THRESHOLD
        exited_early = elapsed < expected_min_time
        if bitrate is None:
            bytes_fallback_bitrate = _estimate_bitrate_from_ffmpeg_bytes_read(
                output,
                duration=duration,
                elapsed=elapsed,
                media_time=last_media_time,
            )
            if bytes_fallback_bitrate is not None and result.returncode == 0:
                bitrate = bytes_fallback_bitrate
                logger.info(
                    "  [ffmpeg fallback] Estimated bitrate from bytes read: "
                    f"{bytes_fallback_bitrate:.2f} kbps"
                )

        if bitrate is None:
            logger.warning(
                f"  [!] No bitrate detected — ffmpeg produced no valid stats lines "
                f"(elapsed={elapsed:.2f}s, expected ~{duration}s). "
                f"Bitrate is unavailable and should not be reused for scoring."
            )
            logger.debug(f"  Searched {len(output.splitlines())} lines of output")
            if exited_early or result.returncode != 0:
                if result.returncode != 0:
                    logger.warning(f"  [!] ffmpeg exited with code {result.returncode}")
                else:
                    logger.warning(f"  [!] ffmpeg completed in {elapsed:.2f}s (expected ~{duration}s)")

                error_patterns = [
                    "Connection refused", "Connection timed out", "Invalid data found",
                    "Server returned", "404 Not Found", "403 Forbidden", "401 Unauthorized",
                    "No route to host", "could not find codec", "Protocol not found",
                    "Error opening input", "Operation timed out", "I/O error",
                    "HTTP error", "SSL", "TLS", "Certificate"
                ]
                _log_ffmpeg_errors(output, logger, error_patterns)

        logger.debug(f"  Analysis completed in {elapsed:.2f}s")

    except subprocess.TimeoutExpired:
        logger.warning(f"Timeout ({actual_timeout}s) while fetching bitrate")
        status = "Timeout"
        elapsed = actual_timeout
    except Exception as e:
        logger.error(f"Bitrate check failed: {e}")
        status = "Error"
        elapsed = 0

    return bitrate, status, elapsed



def _probe_stream_for_loops(
    url: str,
    stream_tag: str,
    probe_duration: int = _LOOP_PROBE_DURATION,
    user_agent: str = 'VLC/3.0.14',
    hardware_acceleration: Optional[Dict[str, Any]] = None,
    headers: Optional[str] = None,
    should_abort: Optional[Callable[[], bool]] = None,
) -> 'tuple[bool, float | None, int]':
    """
    Probe a stream for looping content using a single lightweight FFmpeg process.

    Architecture — one provider connection, one FFmpeg process, one output:

        FFmpeg -i <url> -t <probe_duration>
            └── stdout (subprocess.PIPE)   32x32 grayscale PPM frames
                                           consumed by SidecarLoopDetector
                                           in a daemon thread

    Runs sequentially after quality analysis — the quality analysis connection
    has already been closed before this is called.

    Args:
        url:            Stream URL to probe.
        stream_tag:     Short identifier for log messages (hostname/path).
        probe_duration: Seconds to run. Clamped to
                        [_LOOP_PROBE_DURATION_MIN, _LOOP_PROBE_DURATION_MAX].
        user_agent:     HTTP User-Agent forwarded to FFmpeg.
        hardware_acceleration: Optional ffmpeg hwaccel config; CPU remains default.
        headers:        Optional HTTP headers forwarded to FFmpeg.
        should_abort:   Optional callback polled while FFmpeg is running. When
                        it returns True, the probe terminates early.

    Returns:
        (loop_detected, loop_duration_secs, frames_processed)
        loop_duration_secs is None when loop_detected is False.
        frames_processed is 0 when the probe produced no usable frames.
    """
    try:
        from apps.stream.sidecar_loop_detector import SidecarLoopDetector
    except ImportError:
        logger.error(f"[loop-probe:{stream_tag}] SidecarLoopDetector unavailable")
        return False, None, 0

    clamped = max(_LOOP_PROBE_DURATION_MIN, min(_LOOP_PROBE_DURATION_MAX, probe_duration))

    logger.info(
        f"[loop-probe:{stream_tag}] Starting {clamped}s probe "
        f"(hamming_tolerance={_LOOP_PROBE_HAMMING_TOLERANCE}, "
        f"sequence_length=3, duration_threshold=10.0s, "
        f"ffmpeg_fps=1, media_time_sampling=true)"
    )

    hwaccel_config = _resolve_ffmpeg_hwaccel_config(hardware_acceleration)
    hwaccel_args = _get_ffmpeg_hwaccel_args(hwaccel_config)
    _log_ffmpeg_hwaccel_request(
        f"loop probe {stream_tag}",
        hwaccel_config,
        hwaccel_args,
        decode_filters=True,
    )

    cmd = [
        'ffmpeg',
        '-hide_banner',
        '-nostdin',
        '-loglevel', 'warning',
        '-user_agent', user_agent,
    ]
    if headers:
        cmd.extend(['-headers', headers])
    cmd.extend(hwaccel_args + [
        '-i', url,
        '-t', str(clamped),
        '-map', '0:v:0',
        '-an', '-sn',
        '-vf', 'fps=1,scale=32:32:flags=fast_bilinear,format=gray',
        '-c:v', 'ppm',
        '-f', 'image2pipe',
        'pipe:1',
    ])
    fallback_cmd = None
    if hwaccel_args and hwaccel_config.get('allow_fallback', True):
        fallback_cmd = [
            'ffmpeg',
            '-hide_banner',
            '-nostdin',
            '-loglevel', 'warning',
            '-user_agent', user_agent,
        ]
        if headers:
            fallback_cmd.extend(['-headers', headers])
        fallback_cmd.extend([
            '-i', url,
            '-t', str(clamped),
            '-map', '0:v:0',
            '-an', '-sn',
            '-vf', 'fps=1,scale=32:32:flags=fast_bilinear,format=gray',
            '-c:v', 'ppm',
            '-f', 'image2pipe',
            'pipe:1',
        ])

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            bufsize=0,
        )
    except Exception as exc:
        logger.error(f"[loop-probe:{stream_tag}] FFmpeg failed to start: {exc}")
        return False, None, 0

    # FFmpeg can write more than a pipe buffer of warnings while producing
    # frames. Drain stderr concurrently with stdout, before waiting for the
    # process, or FFmpeg can block forever on a full stderr pipe. Keep a bounded
    # prefix and tail for failure diagnostics, including early device errors.
    stderr_prefix = bytearray()
    stderr_tail = bytearray()

    def _drain_stderr() -> None:
        try:
            while chunk := proc.stderr.read(4096):
                if len(stderr_prefix) < 4096:
                    stderr_prefix.extend(chunk[:4096 - len(stderr_prefix)])
                stderr_tail.extend(chunk)
                if len(stderr_tail) > 8192:
                    del stderr_tail[:-8192]
        except Exception as exc:
            logger.debug("[loop-probe:%s] Could not drain FFmpeg stderr: %s", stream_tag, exc)

    stderr_reader = threading.Thread(
        target=_drain_stderr, daemon=True,
        name=f"LoopProbe-Stderr[{stream_tag}]",
    )
    frames_done   = [0]
    loop_detected = False
    loop_duration = None

    def _reader():
        nonlocal loop_detected, loop_duration
        logger.debug(f"[loop-probe:{stream_tag}] Reader thread started")
        max_media_frames = clamped + 2
        try:
            while not detector.is_closed:
                frame_data = detector._read_ppm_frame()
                if not frame_data:
                    logger.debug(f"[loop-probe:{stream_tag}] Pipe EOF — reader exiting")
                    break

                wall_time = time.monotonic()
                detector.last_frame_time = wall_time
                # FFmpeg already emits one frame per media second via fps=1.
                # Dispatcharr may deliver buffered media faster than wall clock,
                # so a second wall-time throttle would discard valid samples.
                media_time = float(frames_done[0])

                try:
                    img = Image.open(io.BytesIO(frame_data))
                    h   = detector.frame_signature(img)
                    detector.buffer.append((media_time, h))
                    frames_done[0] += 1

                    display_hash = h.get("phash") if isinstance(h, dict) else h
                    logger.debug(
                        f"[loop-probe:{stream_tag}] "
                        f"frame={frames_done[0]:4d}  hash={display_hash}  buffer={len(detector.buffer)}"
                    )

                    detected = detector.detect_loop(
                        hamming_tolerance=_LOOP_PROBE_HAMMING_TOLERANCE
                    )
                    if detected:
                        detector._is_looping   = True
                        detector._loop_duration = detected
                        loop_detected = True
                        if loop_duration is None or detected > loop_duration:
                            loop_duration = detected
                        logger.debug(
                            f"[loop-probe:{stream_tag}] Loop signal at "
                            f"frame {frames_done[0]}: period={detected:.1f}s"
                        )
                    else:
                        detector._is_looping   = False
                        detector._loop_duration = 0.0

                    if frames_done[0] >= max_media_frames:
                        logger.debug(
                            f"[loop-probe:{stream_tag}] Reached media-frame safety cap "
                            f"({max_media_frames})"
                        )
                        break

                except Exception as frame_err:
                    logger.debug(f"[loop-probe:{stream_tag}] Frame error: {frame_err}")
                    continue

        except Exception as err:
            logger.debug(f"[loop-probe:{stream_tag}] Reader error: {err}")
        finally:
            detector.is_closed = True
            try:
                proc.stdout.close()
            except Exception:
                pass

        if not loop_detected:
            loop_detected = detector.is_looping()
            loop_duration = detector.get_loop_duration() if loop_detected else None

    reader = threading.Thread(
        target=_reader, daemon=True,
        name=f"LoopProbe-Reader[{stream_tag}]"
    )
    # One owner handles cancellation and wait. A stalled input may ignore
    # SIGTERM, so an abort must not wait out the entire probe duration.
    detector = None
    reaped = False
    try:
        detector = SidecarLoopDetector(proc.stdout, stream_id=None)
        stderr_reader.start()
        reader.start()
        deadline = time.monotonic() + clamped + 20
        while True:
            if should_abort and _preemption_requested(should_abort):
                logger.info("[loop-probe:%s] Abort requested", stream_tag)
                try:
                    proc.terminate()
                    proc.wait(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
                    reaped = True
                except (subprocess.TimeoutExpired, OSError):
                    pass  # Force cleanup below, even when termination failed.
                return False, None, 0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning("[loop-probe:%s] FFmpeg exceeded probe timeout", stream_tag)
                break
            try:
                proc.wait(timeout=min(remaining, 0.5) if should_abort else remaining)
                reaped = True
                break
            except subprocess.TimeoutExpired:
                if not should_abort:
                    logger.warning("[loop-probe:%s] FFmpeg exceeded probe timeout", stream_tag)
                    break
    finally:
        if not reaped:
            try:
                proc.kill()
                proc.wait(timeout=PROBE_PREEMPT_PROCESS_GRACE_SECONDS)
            except (subprocess.TimeoutExpired, OSError):
                logger.error("[loop-probe:%s] FFmpeg did not exit after kill", stream_tag)
        if detector is not None:
            detector.is_closed = True
        if reader.is_alive():
            reader.join(timeout=10)
        if stderr_reader.is_alive():
            stderr_reader.join(timeout=2)
        proc.stdout.close()
        proc.stderr.close()

    n = frames_done[0]

    stderr_bytes = (
        bytes(stderr_prefix) + b'\n' + bytes(stderr_tail)
        if len(stderr_prefix) == 4096 else bytes(stderr_tail)
    )
    stderr_out = stderr_bytes.decode('utf-8', errors='replace').strip()

    if n == 0 and fallback_cmd and _looks_like_hwaccel_failure(stderr_out):
        logger.warning(
            "[loop-probe:%s] FFmpeg hardware acceleration failed; retrying on CPU",
            stream_tag,
        )
        return _probe_stream_for_loops(
            url=url,
            stream_tag=stream_tag,
            probe_duration=probe_duration,
            user_agent=user_agent,
            hardware_acceleration={'enabled': False},
            headers=headers,
            should_abort=should_abort,
        )

    if n == 0:
        logger.warning(
            f"[loop-probe:{stream_tag}] 0 frames received — loop detection "
            f"inconclusive. Stream may not expose decodable video frames."
        )
        if stderr_out:
            logger.warning(f"[loop-probe:{stream_tag}] FFmpeg said: {scrub_urls(stderr_out[:300])}")
    elif loop_detected:
        logger.warning(
            f"[loop-probe:{stream_tag}] LOOP DETECTED — "
            f"period~{loop_duration:.1f}s  frames={n}"
        )
    else:
        logger.info(
            f"[loop-probe:{stream_tag}] Clean — no loop detected  frames={n}"
        )

    return loop_detected, loop_duration, n


def _analysis_failure_context(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: value for key, value in {
            'elapsed_seconds': result.get('elapsed_time'),
            'timeout_seconds': result.get('timeout_seconds'),
            'operation_timeout_seconds': result.get('operation_timeout_seconds'),
            'ffmpeg_duration_seconds': result.get('ffmpeg_duration_seconds', result.get('ffmpeg_duration')),
            'startup_buffer_seconds': result.get('startup_buffer_seconds', result.get('stream_startup_buffer')),
            'attempt': result.get('attempt'),
            'attempts': result.get('attempts'),
            'max_attempts': result.get('max_attempts'),
            'stage': result.get('stage') or 'stream analysis',
            'message': result.get('error_message'),
        }.items()
        if value not in (None, '', [], {})
    }


def _stamp_analysis_failure_reason(result: Dict[str, Any]) -> None:
    status = str(result.get('status') or '').strip().lower()
    if status in {'timeout', 'stream_timeout', 'probe_timeout'}:
        result['quality_reason'] = 'offline'
        result['quality_reason_detail'] = 'stream_timeout'
        result['quality_reason_context'] = _analysis_failure_context(result)
    elif status in {'error', 'failed'}:
        result['quality_reason'] = 'offline'
        result['quality_reason_detail'] = 'error'
        result['quality_reason_context'] = _analysis_failure_context(result)


def _missing_bitrate_context(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: value for key, value in {
            'bitrate_source': result.get('bitrate_source'),
            'ffprobe_fallback_ran': result.get('ffprobe_fallback_ran'),
            'ffprobe_fallback_reason': result.get('ffprobe_fallback_reason'),
            'ffprobe_fallback_elapsed_time': result.get('ffprobe_fallback_elapsed_time'),
            'elapsed_seconds': result.get('elapsed_time'),
            'ffmpeg_duration_seconds': result.get('ffmpeg_duration_seconds', result.get('ffmpeg_duration')),
            'attempt': result.get('attempt'),
            'attempts': result.get('attempts'),
            'max_attempts': result.get('max_attempts'),
            'stage': result.get('stage') or 'stream analysis',
        }.items()
        if value not in (None, '', [], {})
    }


def _measure_video_startup_ms(url, user_agent, timeout, preempt_check=None):
    """Time a fresh connection from FFmpeg launch to its first decoded video frame."""
    if preempt_check and _preemption_requested(preempt_check):
        return None
    command = [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
        '-user_agent', user_agent, *_get_ffmpeg_extra_args(), '-i', url,
        '-map', '0:v:0', '-frames:v', '1', '-vf', 'scale=1:1,format=gray',
        '-threads', '1', '-f', 'rawvideo', '-flush_packets', '1', 'pipe:1',
    ]
    started = time.monotonic()
    deadline = started + timeout
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    finished = threading.Event()
    measurement = None

    def read_frame():
        nonlocal measurement
        try:
            if process.stdout.read(1):
                received = time.monotonic()
                if received <= deadline:
                    measurement = max(1, round((received - started) * 1000))
        finally:
            finished.set()

    reader = threading.Thread(target=read_frame, daemon=True)
    reader.start()
    try:
        while not finished.wait(0.1):
            if time.monotonic() >= deadline or (preempt_check and _preemption_requested(preempt_check)):
                return None
        return measurement
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        reader.join()
        process.stdout.close()


def analyze_stream(
    stream_url: str,
    stream_id: int,
    stream_name: str = "Unknown",
    ffmpeg_duration: int = 30,
    timeout: int = 30,
    retries: int = 1,
    retry_delay: int = 10,
    user_agent: str = 'VLC/3.0.14',
    stream_startup_buffer: int = 10,
    blank_check_enabled: bool = False,
    blank_check_min_duration: float = 2.0,
    blank_check_pixel_threshold: float = 0.10,
    blank_check_ratio_threshold: float = 0.80,
    freeze_check_enabled: bool = False,
    freeze_check_min_duration: float = 5.0,
    freeze_check_noise_threshold: float = 0.001,
    freeze_check_ratio_threshold: float = 0.80,
    hardware_acceleration: Optional[Dict[str, Any]] = None,
    preempt_check: Optional[Callable[[], bool]] = None,
    defer_missing_bitrate_retry: bool = False,
    retry_missing_bitrate: bool = True,
    minimum_probe_completion_percent: float = 80,
    measure_startup_time: bool = False,
    silence_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Perform complete stream analysis including codec, resolution, FPS, bitrate, and audio.

    This is the main entry point for stream checking. Uses a single ffmpeg call to extract
    all information, reducing network overhead and processing time compared to the previous
    two-step process (ffprobe + ffmpeg).

    Args:
        stream_url: URL of the stream to analyze
        stream_id: Unique identifier for the stream
        stream_name: Human-readable name for the stream
        ffmpeg_duration: Duration in seconds for analysis
        timeout: Timeout in seconds for the operation
        retries: Number of retry attempts on failure (0 = try once with no retries,
                 1 = try once then retry once if failed, 2 = try once then retry twice, etc.)
        retry_delay: Delay in seconds between retries
        user_agent: User agent string to use for HTTP requests
        stream_startup_buffer: Buffer in seconds for stream startup (default: 10s)
        blank_check_enabled: Run blank-screen detection in a separate visual probe
        blank_check_min_duration: Minimum continuous black duration in seconds
        blank_check_pixel_threshold: blackdetect pixel threshold
        blank_check_ratio_threshold: Probe-window ratio required to flag blank
        freeze_check_enabled: Run frozen-picture detection in a separate visual probe
        freeze_check_min_duration: Minimum continuous frozen duration in seconds
        freeze_check_noise_threshold: freezedetect noise threshold
        freeze_check_ratio_threshold: Probe-window ratio required to flag frozen
        hardware_acceleration: Optional ffmpeg hwaccel config; CPU remains default
        preempt_check: Optional callback returning True when a real viewer needs capacity
        defer_missing_bitrate_retry: Return a completed missing-bitrate result after
            the first successful basis probe so the caller can retry it later without
            competing with the initial parallel channel scan.
        retry_missing_bitrate: Whether a completed OK probe without bitrate may
            trigger a bitrate-only retry. Error and early-exit retries are separate.
        silence_config: Optional stream_checking settings for silence and audio health

    Returns:
        Dictionary containing analysis results with keys:
        - stream_id, stream_name, stream_url, timestamp
        - video_codec, audio_codec, resolution, fps, bitrate_kbps
        - hdr_format, pixel_format, audio_sample_rate, audio_channels
        - channel_layout, audio_bitrate, status
    """
    stream_startup_buffer = effective_stream_startup_buffer(stream_url, stream_startup_buffer)
    stream_audit_ref = stream_ref(stream_id, stream_url)
    silence_data = unknown_audio(silence_config)

    if logger.isEnabledFor(logging.DEBUG):
        logger.info(f"Analyzing stream: {stream_audit_ref}")
    else:
        logger.debug(f"Checking {stream_audit_ref}")

    result = {
        **silence_data,
        'stream_id': stream_id,
        'stream_name': stream_name,
        'stream_url': stream_url,
        'timestamp': datetime.now().isoformat(),
        'video_codec': 'N/A',
        'audio_codec': 'N/A',
        'audio_stream_present': None,
        'resolution': '0x0',
        'fps': 0,
        'bitrate_kbps': None,
        'hdr_format': None,
        'pixel_format': None,
        'audio_sample_rate': None,
        'audio_channels': None,
        'channel_layout': None,
        'audio_bitrate': None,
        'status': 'Error',
        'elapsed_time': 0,
        'ffmpeg_duration': ffmpeg_duration,
        'ffmpeg_duration_seconds': ffmpeg_duration,
        'timeout_seconds': timeout + ffmpeg_duration + stream_startup_buffer,
        'operation_timeout_seconds': timeout,
        'stream_startup_buffer': stream_startup_buffer,
        'startup_buffer_seconds': stream_startup_buffer,
        'attempt': 0,
        'attempts': 0,
        'max_attempts': retries + 1,
        'stage': 'stream analysis',
        'blank_probe_ran': False,
        'blank_detected': False,
        'blank_duration_secs': None,
        'blank_ratio': None,
        'blank_segments': [],
        'freeze_probe_ran': False,
        'freeze_detected': False,
        'freeze_duration_secs': None,
        'freeze_ratio': None,
        'freeze_segments': [],
        'visual_probe_ran': False,
        'visual_probe_completed': False,
        'visual_probe_incomplete': False,
        'visual_probe_incomplete_reason': 'none',
        'visual_probe_requested_duration_seconds': None,
        'visual_probe_minimum_duration_seconds': None,
        'visual_probe_duration_seconds': None,
        'visual_probe_duration_adjusted': False,
        'visual_probe_duration_adjustment_reason': 'none',
        'visual_probe_elapsed_time': None,
        'preempted': False,
        'preempt_reason': None,
        'ffprobe_fallback_ran': False,
        'ffprobe_fallback_reason': None,
        'ffprobe_fallback_elapsed_time': None,
        'quality_reason': 'offline',
        'quality_reason_detail': 'error',
        'quality_reason_context': {},
        'measurement_incomplete': False,
        'measurement_incomplete_reason': 'none',
        'measurement_incomplete_context': {},
        'bitrate_recheck_required': False,
    }

    try:
        total_attempts = retries + 1
        for attempt in range(total_attempts):
            if attempt > 0:
                # A cancelled or failed retry must not persist the previous verdict.
                result['audio_stream_present'] = None
                result.update(silence_data)
                if logger.isEnabledFor(logging.DEBUG):
                    logger.info(
                        f"  Retry attempt {attempt} of {retries} "
                        f"(attempt {attempt + 1} of {total_attempts}) for {stream_audit_ref}"
                    )
                else:
                    logger.info(f"  Retry {attempt + 1}/{total_attempts} for {stream_audit_ref}")
                try:
                    _sleep_with_preemption(retry_delay, preempt_check)
                except StreamProbePreempted:
                    logger.info(
                        f"  {stream_audit_ref}: Retry wait preempted for active viewer capacity"
                    )
                    result.update({
                        'status': 'PREEMPTED',
                        'preempted': True,
                        'preempt_reason': 'viewer_preempted',
                        'elapsed_time': 0,
                        'attempt': attempt,
                        'attempts': attempt,
                        'max_attempts': total_attempts,
                        'stage': 'stream analysis retry wait',
                        'quality_reason': None,
                        'quality_reason_detail': None,
                        'quality_reason_context': {},
                        'measurement_incomplete': False,
                        'measurement_incomplete_reason': 'none',
                        'measurement_incomplete_context': {},
                        'bitrate_recheck_required': False,
                    })
                    return result

            try:
                if logger.isEnabledFor(logging.DEBUG):
                    logger.info("  Analyzing stream (basis probe plus optional visual probe)...")

                result_data = get_stream_info_and_bitrate(
                    url=stream_url,
                    duration=ffmpeg_duration,
                    timeout=timeout,
                    user_agent=user_agent,
                    stream_startup_buffer=stream_startup_buffer,
                    blank_check_enabled=blank_check_enabled,
                    blank_check_min_duration=blank_check_min_duration,
                    blank_check_pixel_threshold=blank_check_pixel_threshold,
                    blank_check_ratio_threshold=blank_check_ratio_threshold,
                    freeze_check_enabled=freeze_check_enabled,
                    freeze_check_min_duration=freeze_check_min_duration,
                    freeze_check_noise_threshold=freeze_check_noise_threshold,
                    freeze_check_ratio_threshold=freeze_check_ratio_threshold,
                    hardware_acceleration=hardware_acceleration,
                    preempt_check=preempt_check,
                    silence_config=silence_config,
                )

                result = {
                    **{key: result_data.get(key, default) for key, default in silence_data.items()},
                    'stream_id': stream_id,
                    'stream_name': stream_name,
                    'stream_url': stream_url,
                    'timestamp': datetime.now().isoformat(),
                    'video_codec': result_data['video_codec'],
                    'audio_codec': result_data['audio_codec'],
                    'audio_stream_present': result_data.get('audio_stream_present'),
                    'resolution': result_data['resolution'],
                    'fps': result_data['fps'],
                    'bitrate_kbps': result_data['bitrate_kbps'],
                    'bitrate_source': result_data.get('bitrate_source'),
                    'hdr_format': result_data['hdr_format'],
                    'pixel_format': result_data['pixel_format'],
                    'audio_sample_rate': result_data['audio_sample_rate'],
                    'audio_channels': result_data['audio_channels'],
                    'channel_layout': result_data['channel_layout'],
                    'audio_bitrate': result_data['audio_bitrate'],
                    'status': result_data['status'],
                    'elapsed_time': result_data.get('elapsed_time', 0),
                    'ffmpeg_exit_code': result_data.get('ffmpeg_exit_code'),
                    'ffmpeg_error_detected': result_data.get('ffmpeg_error_detected', False),
                    'probe_media_seconds': result_data.get('probe_media_seconds'),
                    'minimum_probe_completion_percent': normalize_minimum_probe_completion_percent(
                        minimum_probe_completion_percent,
                    ),
                    'ffmpeg_duration': ffmpeg_duration,
                    'ffmpeg_duration_seconds': result_data.get('ffmpeg_duration_seconds', ffmpeg_duration),
                    'timeout_seconds': result_data.get(
                        'timeout_seconds',
                        timeout + ffmpeg_duration + stream_startup_buffer,
                    ),
                    'operation_timeout_seconds': result_data.get('operation_timeout_seconds', timeout),
                    'stream_startup_buffer': stream_startup_buffer,
                    'startup_buffer_seconds': result_data.get('startup_buffer_seconds', stream_startup_buffer),
                    'attempt': attempt + 1,
                    'attempts': attempt + 1,
                    'max_attempts': total_attempts,
                    'stage': 'stream analysis',
                    'blank_probe_ran': result_data.get('blank_probe_ran', False),
                    'blank_detected': result_data.get('blank_detected', False),
                    'blank_duration_secs': result_data.get('blank_duration_secs'),
                    'blank_ratio': result_data.get('blank_ratio'),
                    'blank_segments': result_data.get('blank_segments', []),
                    'freeze_probe_ran': result_data.get('freeze_probe_ran', False),
                    'freeze_detected': result_data.get('freeze_detected', False),
                    'freeze_duration_secs': result_data.get('freeze_duration_secs'),
                    'freeze_ratio': result_data.get('freeze_ratio'),
                    'freeze_segments': result_data.get('freeze_segments', []),
                    'visual_probe_ran': bool(result_data.get('visual_probe_ran')),
                    'visual_probe_completed': bool(result_data.get('visual_probe_completed')),
                    'visual_probe_incomplete': bool(result_data.get('visual_probe_incomplete')),
                    'visual_probe_incomplete_reason': result_data.get('visual_probe_incomplete_reason') or 'none',
                    'visual_probe_requested_duration_seconds': result_data.get(
                        'visual_probe_requested_duration_seconds'
                    ),
                    'visual_probe_minimum_duration_seconds': result_data.get(
                        'visual_probe_minimum_duration_seconds'
                    ),
                    'visual_probe_duration_seconds': result_data.get('visual_probe_duration_seconds'),
                    'visual_probe_duration_adjusted': bool(
                        result_data.get('visual_probe_duration_adjusted')
                    ),
                    'visual_probe_duration_adjustment_reason': (
                        result_data.get('visual_probe_duration_adjustment_reason') or 'none'
                    ),
                    'visual_probe_elapsed_time': result_data.get('visual_probe_elapsed_time'),
                    'preempted': bool(result_data.get('preempted')),
                    'preempt_reason': result_data.get('preempt_reason'),
                    'ffprobe_fallback_ran': bool(result_data.get('ffprobe_fallback_ran')),
                    'ffprobe_fallback_reason': result_data.get('ffprobe_fallback_reason'),
                    'ffprobe_fallback_elapsed_time': result_data.get('ffprobe_fallback_elapsed_time'),
                    'measurement_incomplete': bool(result_data.get('measurement_incomplete')),
                    'measurement_incomplete_reason': result_data.get('measurement_incomplete_reason') or 'none',
                    'measurement_incomplete_context': result_data.get('measurement_incomplete_context') or {},
                    'bitrate_recheck_required': bool(result_data.get('bitrate_recheck_required')),
                }
                if result['status'] == 'OK':
                    result['quality_reason'] = 'none'
                    result['quality_reason_detail'] = 'none'
                    result['quality_reason_context'] = {}
                    if result.get('bitrate_kbps') is None:
                        result['measurement_incomplete'] = True
                        result['measurement_incomplete_reason'] = 'missing_bitrate'
                        result['measurement_incomplete_context'] = _missing_bitrate_context(result)
                        result['bitrate_recheck_required'] = True
                else:
                    _stamp_analysis_failure_reason(result)

                if result.get('blank_probe_ran'):
                    blank_duration = float(result.get('blank_duration_secs') or 0.0)
                    blank_ratio = float(result.get('blank_ratio') or 0.0)
                    blank_segments_count = len(result.get('blank_segments') or [])
                    log_method = logger.warning if result.get('blank_detected') else logger.info
                    log_method(
                        f"  [blank-detect] stream_ref={_audit_ref('stream', stream_id)}: "
                        f"detected={bool(result.get('blank_detected'))}, "
                        f"blank_duration={blank_duration:.1f}s, "
                        f"ratio={blank_ratio:.3f}, "
                        f"segments={blank_segments_count}"
                    )

                if result.get('freeze_probe_ran'):
                    freeze_duration = float(result.get('freeze_duration_secs') or 0.0)
                    freeze_ratio = float(result.get('freeze_ratio') or 0.0)
                    freeze_segments_count = len(result.get('freeze_segments') or [])
                    log_method = logger.warning if result.get('freeze_detected') else logger.info
                    log_method(
                        f"  [freeze-detect] stream_ref={_audit_ref('stream', stream_id)}: "
                        f"detected={bool(result.get('freeze_detected'))}, "
                        f"freeze_duration={freeze_duration:.1f}s, "
                        f"ratio={freeze_ratio:.3f}, "
                        f"segments={freeze_segments_count}"
                    )

                if logger.isEnabledFor(logging.DEBUG):
                    if result['video_codec'] != 'N/A' or result['resolution'] != '0x0':
                        logger.info(f"    Video: {result['video_codec']}, {result['resolution']}, {result['fps']} FPS")
                    else:
                        logger.warning("    No video info found")

                    if result['audio_codec'] != 'N/A':
                        logger.info(f"    Audio: {result['audio_codec']}")
                    else:
                        logger.warning("    No audio info found")

                    if result['status'] == "OK":
                        if result['bitrate_kbps'] is not None:
                            logger.info(f"    Bitrate: {result['bitrate_kbps']:.2f} kbps (elapsed: {result_data['elapsed_time']:.2f}s)")
                        else:
                            logger.warning(f"    Bitrate detection failed (elapsed: {result_data['elapsed_time']:.2f}s)")
                        logger.info(f"  Stream analysis complete for {stream_audit_ref}")
                    else:
                        logger.warning(f"    Status: {result['status']} (elapsed: {result_data['elapsed_time']:.2f}s)")
                else:
                    if result['status'] == "OK":
                        bitrate_str = f"{result['bitrate_kbps']:.2f} kbps" if result['bitrate_kbps'] is not None else "N/A"
                        hdr_str = f", {result['hdr_format']}" if result.get('hdr_format') else ""
                        logger.info(f"  {stream_audit_ref}: {result['resolution']}, {result['fps']} FPS, {bitrate_str}, {result['video_codec']}/{result['audio_codec']}{hdr_str} ({result_data['elapsed_time']:.2f}s)")
                    else:
                        logger.warning(f"  {stream_audit_ref}: Check failed - {result['status']} ({result_data['elapsed_time']:.2f}s)")

                if result.get('preempted'):
                    logger.info(
                        f"  {stream_audit_ref}: Check preempted for active viewer capacity"
                    )
                    break
                if result['status'] == "OK":
                    # Check whether FFmpeg ran for a meaningful portion of the
                    # probe window.  A stream that exits early produced partial
                    # data that is not representative of sustained delivery.
                    # Give it another attempt rather than accepting the result.
                    elapsed  = result_data.get('elapsed_time', ffmpeg_duration)
                    completed, result['probe_completion_basis'] = probe_window_completion(result)
                    if not completed and result['audio_stream_present'] is False:
                        result['audio_stream_present'] = None
                    missing_bitrate = result.get('bitrate_kbps') is None
                    if completed and missing_bitrate and not retry_missing_bitrate:
                        logger.info(
                            f"  {stream_audit_ref}: completed probe without bitrate; "
                            "bitrate-only retry disabled"
                        )
                        break
                    if completed and missing_bitrate and defer_missing_bitrate_retry:
                        logger.warning(
                            f"  {stream_audit_ref}: completed probe without bitrate "
                            f"({elapsed:.1f}s/{ffmpeg_duration}s) - deferring retry "
                            "until the initial channel scan is complete"
                        )
                        break
                    if completed and missing_bitrate and attempt < total_attempts - 1:
                        logger.warning(
                            f"  {stream_audit_ref}: completed probe without bitrate "
                            f"({elapsed:.1f}s/{ffmpeg_duration}s) - retrying "
                            f"(attempt {attempt + 2}/{total_attempts})"
                        )
                    elif completed:
                        break
                    elif attempt < total_attempts - 1:
                        if logger.isEnabledFor(logging.DEBUG):
                            logger.warning(
                                f"  Stream {stream_audit_ref} exited early "
                                f"({elapsed:.1f}s / {ffmpeg_duration}s expected) — "
                                f"retrying (attempt {attempt + 2}/{total_attempts})"
                            )
                        else:
                            logger.warning(
                                f"  {stream_audit_ref} exited early "
                                f"({elapsed:.1f}s/{ffmpeg_duration}s) — "
                                f"retrying (attempt {attempt + 2}/{total_attempts})"
                            )
                    # If this was the last attempt, fall through without break.
                    # is_stream_dead() will classify it as 'unstable'.
                else:
                    if attempt < total_attempts - 1:
                        if logger.isEnabledFor(logging.DEBUG):
                            logger.warning(
                                f"  Stream {stream_audit_ref} failed with status "
                                f"'{result['status']}'. Retrying in {retry_delay} seconds..."
                            )
                        else:
                            logger.warning(
                                f"  Retrying {stream_audit_ref} in {retry_delay}s "
                                f"(attempt {attempt + 2}/{total_attempts})"
                            )

            except Exception as inner_e:
                result.update({
                    'status': 'Error',
                    'elapsed_time': 0,
                    'ffmpeg_duration': ffmpeg_duration,
                    'ffmpeg_duration_seconds': ffmpeg_duration,
                    'timeout_seconds': timeout + ffmpeg_duration + stream_startup_buffer,
                    'operation_timeout_seconds': timeout,
                    'stream_startup_buffer': stream_startup_buffer,
                    'startup_buffer_seconds': stream_startup_buffer,
                    'attempt': attempt + 1,
                    'attempts': attempt + 1,
                    'max_attempts': total_attempts,
                    'stage': 'stream analysis',
                    'error_message': scrub_urls(str(inner_e))[:300],
                })
                _stamp_analysis_failure_reason(result)
                logger.error(
                    f"  Exception during stream analysis "
                    f"(attempt {attempt + 1} of {total_attempts}) for {stream_audit_ref}: "
                    f"{scrub_urls(inner_e)}"
                )
                if attempt < total_attempts - 1:
                    logger.warning(f"  Retrying in {retry_delay} seconds...")

    except Exception as outer_e:
        result.update({
            'status': 'Error',
            'error_message': scrub_urls(str(outer_e))[:300],
            'stage': 'stream analysis',
        })
        _stamp_analysis_failure_reason(result)
        logger.error(f"Unexpected error in analyze_stream for {stream_audit_ref}: {scrub_urls(outer_e)}")

    if silence_data and (
        result.get('preempted') or result['status'] != 'OK' or result.get('measurement_incomplete')
        or not probe_window_completion(result)[0]
    ):
        if result.get('silent_audio_detected') is not None:
            result.update(unknown_silence(
                ran=result['silent_audio_probe_ran'], tracks=result['silent_audio_track_count'],
            ))
        if (result.get('audio_health') or {}).get('reason') == 'none':
            result['audio_health'] = {'reason': 'incomplete'}

    # A new basis measurement supersedes any previous startup sample.
    result['startup_time_ms'] = None
    if measure_startup_time and result.get('status') == 'OK':
        # The scheduler still owns the provider slot. The main probe has closed.
        result['startup_time_ms'] = _measure_video_startup_ms(
            stream_url, user_agent, max(1, timeout + stream_startup_buffer), preempt_check,
        )
    return result
