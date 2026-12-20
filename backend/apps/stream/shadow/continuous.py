"""Run the continuous probe until the viewer leaves or the source changes."""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

from apps.stream.proxy_probe_session import with_proxy_session
from apps.stream.stream_check_utils import (
    BLACK_DURATION_RE,
    BLACK_END_RE,
    BLACK_START_RE,
    FREEZE_DURATION_RE,
    FREEZE_END_RE,
    FREEZE_START_RE,
)
from apps.stream.shadow.common import (
    DEFAULT_CONFIG,
    FFMPEG_FRAME_RE,
    NO_DECODABLE_FRAME_ERROR_PATTERNS,
    SILENCE_DURATION_RE,
    SILENCE_END_RE,
    SILENCE_START_RE,
    logger,
)


class ShadowContinuousProbeMixin:
    @with_proxy_session
    def _run_blank_probe_until_viewer_left(
        self,
        url: str,
        config: Dict[str, Any],
        udi: Any,
        target: Dict[str, Any],
        *,
        continuous: bool = True,
    ) -> Dict[str, Any]:
        if self._probe_cancelled(config):
            return {"blank_detected": False, "stopped": True}
        command, duration = self._blank_probe_command(url, config, continuous=continuous)
        offline_image_probe = self._run_offline_image_probe(url, config)
        if self._probe_cancelled(config):
            return {"blank_detected": False, "stopped": True}
        if offline_image_probe.get("offline_image_detected"):
            return {
                "blank_detected": False,
                "freeze_detected": False,
                "no_decodable_frames_detected": False,
                "garbled_audio_detected": False,
                "silent_audio_detected": False,
                **offline_image_probe,
            }
        viewer_left = False
        stopped = False
        detected_reason = ""
        detected_duration = 0.0
        no_decodable_error: Optional[str] = None
        no_decodable_first_seen_wall: Optional[float] = None
        garbled_audio_errors = 0
        first_garbled_audio_error: Optional[str] = None
        active_silence_start: Optional[float] = None
        active_silence_wall: Optional[float] = None
        decoded_frames = 0
        lines: List[str] = []
        line_queue: queue.Queue[str] = queue.Queue()
        probe_started_wall = time.monotonic()
        analysis_window_seconds = self._probe_analysis_window_seconds(config)
        analysis_window_elapsed = False
        analysis_window_duration: Optional[float] = None
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def read_stderr() -> None:
            if process.stderr is None:
                return
            try:
                for line in iter(process.stderr.readline, ""):
                    line_queue.put(line)
            except Exception as exc:
                logger.debug(f"Shadow blank monitor stderr reader stopped: {exc}")

        reader = threading.Thread(
            target=read_stderr,
            name=f"ShadowBlankProbeReader-{str(target.get('channel_uuid') or '')[:8]}",
            daemon=True,
        )
        reader.start()

        try:
            # Continuous probes are protecting a real viewer that is already on
            # the channel. Brief broadcast fades and low-motion content are
            # normal, so blank and freeze both have to occupy their configured
            # share of the bounded analysis window. The absolute minimum still
            # applies when it is stricter than the ratio gate.
            blank_minimum = float(
                config.get("blank_min_duration_seconds", DEFAULT_CONFIG["blank_min_duration_seconds"])
            )
            blank_required = max(
                blank_minimum,
                float(analysis_window_seconds or duration or 1)
                * float(config.get("blank_ratio_threshold", DEFAULT_CONFIG["blank_ratio_threshold"])),
            )
            freeze_required = float(
                config.get("freeze_min_duration_seconds", DEFAULT_CONFIG["freeze_min_duration_seconds"])
            )
            freeze_ratio_required = max(
                freeze_required,
                float(analysis_window_seconds or duration or 1)
                * float(config.get("freeze_ratio_threshold", DEFAULT_CONFIG["freeze_ratio_threshold"])),
            )
            no_decodable_required = float(
                config.get(
                    "no_decodable_frames_min_duration_seconds",
                    DEFAULT_CONFIG["no_decodable_frames_min_duration_seconds"],
                )
            )
            silent_audio_required = float(
                config.get(
                    "silent_audio_min_duration_seconds",
                    DEFAULT_CONFIG["silent_audio_min_duration_seconds"],
                )
            )
            garbled_audio_threshold = int(
                config.get(
                    "garbled_audio_error_threshold",
                    DEFAULT_CONFIG["garbled_audio_error_threshold"],
                )
            )
            last_media_time = 0.0
            active_blank_start: Optional[float] = None
            active_blank_wall: Optional[float] = None
            active_freeze_start: Optional[float] = None
            active_freeze_wall: Optional[float] = None
            last_viewer_poll = 0.0
            saw_audio_stream = False
            saw_video_stream = False
            saw_stream_mapping = False

            def observed_duration(media_start: Optional[float], wall_start: Optional[float]) -> float:
                media_duration = 0.0
                if media_start is not None:
                    media_duration = max(0.0, last_media_time - media_start)
                wall_duration = 0.0
                if wall_start is not None:
                    wall_duration = max(0.0, time.monotonic() - wall_start)
                return max(media_duration, wall_duration)

            def no_decodable_observed_duration() -> float:
                start = no_decodable_first_seen_wall if no_decodable_first_seen_wall is not None else probe_started_wall
                return max(0.0, time.monotonic() - start)

            def mark_detection(reason: str, event_duration: float) -> bool:
                nonlocal detected_reason, detected_duration
                detected_reason = reason
                detected_duration = max(0.0, event_duration)
                if process.poll() is None:
                    process.terminate()
                return True

            while process.poll() is None and not self._probe_cancelled(config):
                now = time.monotonic()
                while True:
                    try:
                        line = line_queue.get_nowait()
                    except queue.Empty:
                        break
                    lines.append(line)

                    if self._line_has_audio_stream(line):
                        saw_audio_stream = True
                    if self._line_has_video_stream(line):
                        saw_video_stream = True
                    if self._line_marks_stream_mapping(line):
                        saw_stream_mapping = True

                    progress_time = self._shadow_parse_ffmpeg_progress_time(line)
                    if progress_time is not None:
                        last_media_time = max(last_media_time, progress_time)

                    for frame_match in FFMPEG_FRAME_RE.finditer(line):
                        try:
                            decoded_frames = max(decoded_frames, int(frame_match.group("frames")))
                        except (TypeError, ValueError):
                            continue

                    if config.get("garbled_audio_detection_enabled") and self._line_is_garbled_audio(line):
                        garbled_audio_errors += 1
                        first_garbled_audio_error = first_garbled_audio_error or line.strip()[:160]
                        if garbled_audio_errors >= garbled_audio_threshold:
                            if mark_detection("garbled_audio", 0.0):
                                break

                    if config.get("silent_audio_detection_enabled"):
                        if saw_video_stream and not saw_audio_stream and (
                            saw_stream_mapping or FFMPEG_FRAME_RE.search(line)
                        ):
                            if mark_detection("silent_audio", max(0.0, now - probe_started_wall)):
                                break

                        silence_start = SILENCE_START_RE.search(line)
                        if silence_start:
                            try:
                                active_silence_start = max(0.0, float(silence_start.group("start")))
                                active_silence_wall = now
                            except (TypeError, ValueError):
                                active_silence_start = None
                                active_silence_wall = None

                        silence_duration = SILENCE_DURATION_RE.search(line)
                        if silence_duration:
                            try:
                                silence_secs = max(0.0, float(silence_duration.group("duration")))
                            except (TypeError, ValueError):
                                silence_secs = 0.0
                            active_silence_start = None
                            active_silence_wall = None
                            if silence_secs >= silent_audio_required:
                                if mark_detection("silent_audio", silence_secs):
                                    break

                        silence_end = SILENCE_END_RE.search(line)
                        if silence_end and active_silence_start is not None:
                            try:
                                silence_secs = max(0.0, float(silence_end.group("end")) - active_silence_start)
                            except (TypeError, ValueError):
                                silence_secs = 0.0
                            active_silence_start = None
                            active_silence_wall = None
                            if silence_secs >= silent_audio_required:
                                if mark_detection("silent_audio", silence_secs):
                                    break

                    if (
                        config.get("no_decodable_frames_detection_enabled", True)
                        and not (decoded_frames > 0 and saw_video_stream)
                    ):
                        lowered_line = line.lower()
                        matched_no_decodable = next(
                            (
                                pattern
                                for pattern in NO_DECODABLE_FRAME_ERROR_PATTERNS
                                if pattern in lowered_line
                            ),
                            None,
                        )
                        if matched_no_decodable and no_decodable_error is None:
                            no_decodable_error = matched_no_decodable
                            no_decodable_first_seen_wall = now

                    blank_start_match = BLACK_START_RE.search(line)
                    if blank_start_match:
                        try:
                            active_blank_start = max(0.0, float(blank_start_match.group("start")))
                            active_blank_wall = now
                        except (TypeError, ValueError):
                            active_blank_start = None
                            active_blank_wall = None

                    blank_end_match = BLACK_END_RE.search(line)
                    if blank_end_match:
                        segment_duration = None
                        duration_match = BLACK_DURATION_RE.search(line)
                        if duration_match:
                            try:
                                segment_duration = max(0.0, float(duration_match.group("duration")))
                            except (TypeError, ValueError):
                                segment_duration = None
                        if segment_duration is None and active_blank_start is not None:
                            try:
                                segment_duration = max(0.0, float(blank_end_match.group("end")) - active_blank_start)
                            except (TypeError, ValueError):
                                segment_duration = 0.0
                        active_blank_start = None
                        active_blank_wall = None
                        if segment_duration is not None and segment_duration >= blank_required:
                            if mark_detection("blank", segment_duration):
                                break

                    freeze_start_match = FREEZE_START_RE.search(line)
                    if freeze_start_match:
                        try:
                            active_freeze_start = max(0.0, float(freeze_start_match.group("start")))
                            active_freeze_wall = now
                        except (TypeError, ValueError):
                            active_freeze_start = None
                            active_freeze_wall = None

                    freeze_end_match = FREEZE_END_RE.search(line)
                    if freeze_end_match:
                        segment_duration = None
                        duration_match = FREEZE_DURATION_RE.search(line)
                        if duration_match:
                            try:
                                segment_duration = max(0.0, float(duration_match.group("duration")))
                            except (TypeError, ValueError):
                                segment_duration = None
                        if segment_duration is None and active_freeze_start is not None:
                            try:
                                segment_duration = max(0.0, float(freeze_end_match.group("end")) - active_freeze_start)
                            except (TypeError, ValueError):
                                segment_duration = 0.0
                        active_freeze_start = None
                        active_freeze_wall = None
                        if segment_duration is not None and segment_duration >= freeze_ratio_required:
                            if mark_detection("freeze", segment_duration):
                                break

                if detected_reason:
                    break

                if (
                    config.get("silent_audio_detection_enabled")
                    and active_silence_start is not None
                    and observed_duration(active_silence_start, active_silence_wall) >= silent_audio_required
                ):
                    mark_detection("silent_audio", observed_duration(active_silence_start, active_silence_wall))
                    break

                if (
                    no_decodable_error
                    and not (decoded_frames > 0 and saw_video_stream)
                    and no_decodable_observed_duration() >= no_decodable_required
                ):
                    mark_detection("no_decodable_frames", no_decodable_observed_duration())
                    break

                if (
                    config.get("no_decodable_frames_detection_enabled", True)
                    and not no_decodable_error
                    and not (decoded_frames > 0 and saw_video_stream)
                    and (saw_audio_stream or saw_video_stream or saw_stream_mapping)
                    and no_decodable_observed_duration() >= no_decodable_required
                ):
                    no_decodable_error = "no decoded video frames"
                    no_decodable_first_seen_wall = probe_started_wall
                    mark_detection("no_decodable_frames", no_decodable_observed_duration())
                    break

                if (
                    active_blank_start is not None
                    and observed_duration(active_blank_start, active_blank_wall) >= blank_required
                ):
                    mark_detection("blank", observed_duration(active_blank_start, active_blank_wall))
                    break

                if (
                    active_freeze_start is not None
                    and observed_duration(active_freeze_start, active_freeze_wall) >= freeze_ratio_required
                ):
                    mark_detection("freeze", observed_duration(active_freeze_start, active_freeze_wall))
                    break

                try:
                    if now - last_viewer_poll >= 1.0:
                        last_viewer_poll = now
                        fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                        if self._real_client_count(fresh_status, config, target) <= 0:
                            viewer_left = True
                            process.terminate()
                            break
                except Exception as exc:
                    logger.warning(f"Shadow blank monitor viewer poll failed: {exc}")

                if now - probe_started_wall >= analysis_window_seconds:
                    analysis_window_elapsed = True
                    analysis_window_duration = max(0.0, now - probe_started_wall)
                    if process.poll() is None:
                        process.terminate()
                    break

                time.sleep(0.2)

            if self._probe_cancelled(config):
                stopped = True
                if process.poll() is None:
                    process.terminate()

            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                stopped = True

            reader.join(timeout=1.0)
            while True:
                try:
                    lines.append(line_queue.get_nowait())
                except queue.Empty:
                    break

            output = "".join(lines)
            no_decodable_probe_duration = no_decodable_observed_duration()
            no_decodable_parsed = self._parse_no_decodable_frames_detection(
                output,
                config,
                observed_duration=no_decodable_probe_duration,
                # Continuous mode intentionally does not treat a fast terminal
                # ffmpeg error as enough by itself. It waits for the configured
                # stall duration so confirmation_count still controls switch speed.
                returncode=0,
            )
            if (
                not detected_reason
                and no_decodable_parsed.get("no_decodable_frames_detected")
                and not viewer_left
                and not stopped
            ):
                detected_reason = "no_decodable_frames"
                detected_duration = float(no_decodable_parsed.get("no_decodable_frames_duration_secs") or 0.0)
            elif (
                not detected_reason
                and no_decodable_error
                and not (decoded_frames > 0 and saw_video_stream)
                and not viewer_left
                and not stopped
            ):
                while (
                    no_decodable_probe_duration < no_decodable_required
                    and not self._probe_cancelled(config)
                ):
                    try:
                        fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                        if self._real_client_count(fresh_status, config, target) <= 0:
                            viewer_left = True
                            break
                    except Exception as exc:
                        logger.warning(f"Shadow blank monitor viewer poll failed: {exc}")
                    time.sleep(0.2)
                    no_decodable_probe_duration = no_decodable_observed_duration()

                no_decodable_parsed = self._parse_no_decodable_frames_detection(
                    output,
                    config,
                    observed_duration=no_decodable_probe_duration,
                    returncode=0,
                )
                if no_decodable_parsed.get("no_decodable_frames_detected") and not viewer_left:
                    detected_reason = "no_decodable_frames"
                    detected_duration = float(no_decodable_parsed.get("no_decodable_frames_duration_secs") or 0.0)

            probe_elapsed_duration = max(0.0, time.monotonic() - probe_started_wall)
            base_probe_duration = (
                float(analysis_window_seconds)
                if detected_reason == "blank"
                else (
                    analysis_window_duration
                    if analysis_window_elapsed and analysis_window_duration is not None
                    else min(
                        float(duration),
                        max(probe_elapsed_duration, last_media_time, detected_duration, 0.001),
                    )
                )
            )
            observed_probe_duration = max(
                base_probe_duration,
                int(last_media_time) if last_media_time else 0,
                int(detected_duration) if detected_duration else 0,
            )
            parsed = self._shadow_parse_blank_detection(
                output,
                observed_probe_duration,
                blank_ratio_threshold=float(config["blank_ratio_threshold"]),
            )
            if config.get("freeze_detection_enabled"):
                parsed.update(self._shadow_parse_freeze_detection(
                    output,
                    observed_probe_duration,
                    freeze_ratio_threshold=float(config["freeze_ratio_threshold"]),
                ))
                parsed.update(self._parse_solid_color_detection(
                    output,
                    config,
                    observed_duration=observed_probe_duration,
                ))
            if not detected_reason and not viewer_left and not stopped:
                flushed_blank_duration = max(
                    (
                        float(segment.get("duration") or 0.0)
                        for segment in parsed.get("blank_segments") or []
                        if isinstance(segment, dict)
                    ),
                    default=0.0,
                )
                if flushed_blank_duration >= blank_required:
                    detected_reason = "blank"
                    detected_duration = flushed_blank_duration
                elif config.get("freeze_detection_enabled"):
                    flushed_freeze_duration = max(
                        (
                            float(segment.get("duration") or 0.0)
                            for segment in parsed.get("freeze_segments") or []
                            if isinstance(segment, dict)
                        ),
                        default=0.0,
                    )
                    if flushed_freeze_duration >= freeze_ratio_required:
                        detected_reason = "freeze"
                        detected_duration = flushed_freeze_duration
            if (
                parsed.get("solid_color_detected")
                and not parsed.get("blank_detected")
                and parsed.get("freeze_detected")
                and detected_reason in {"", "freeze"}
                and not viewer_left
                and not stopped
            ):
                detected_reason = "solid_color"
                detected_duration = max(
                    detected_duration,
                    float(parsed.get("solid_color_duration_secs") or 0.0),
                    float(parsed.get("freeze_duration_secs") or 0.0),
                )
            parsed.update(self._parse_audio_detection(
                output,
                config,
                observed_duration=max(detected_duration, time.monotonic() - probe_started_wall),
            ))
            if saw_audio_stream and parsed.get("audio_stream_present") is None:
                parsed["audio_stream_present"] = True
            parsed.update(no_decodable_parsed)
            parsed.update(offline_image_probe)
            parsed["returncode"] = process.returncode
            if detected_reason == "blank":
                parsed["blank_detected"] = True
                parsed["blank_duration_secs"] = round(detected_duration, 3)
                parsed["blank_ratio"] = round(
                    min(1.0, detected_duration / float(observed_probe_duration or 1)),
                    4,
                )
            elif detected_reason == "freeze":
                parsed.setdefault("blank_detected", False)
                parsed["freeze_detected"] = True
                parsed["freeze_duration_secs"] = round(detected_duration, 3)
                freeze_ratio_duration = (
                    analysis_window_duration
                    if analysis_window_duration is not None
                    else analysis_window_seconds
                )
                parsed["freeze_ratio"] = round(
                    min(1.0, detected_duration / float(freeze_ratio_duration or duration or 1)),
                    4,
                )
            elif detected_reason == "solid_color":
                parsed.setdefault("blank_detected", False)
                parsed.setdefault("freeze_detected", True)
                parsed["solid_color_detected"] = True
                parsed["solid_color_duration_secs"] = round(detected_duration, 3)
            elif detected_reason == "no_decodable_frames":
                parsed.setdefault("blank_detected", False)
                parsed.setdefault("freeze_detected", False)
                parsed["no_decodable_frames_detected"] = True
                parsed["no_decodable_frames_duration_secs"] = round(detected_duration, 3)
                parsed["no_decodable_frames_error"] = (
                    no_decodable_parsed.get("no_decodable_frames_error")
                    or no_decodable_error
                )
            elif detected_reason == "garbled_audio":
                parsed.setdefault("blank_detected", False)
                parsed.setdefault("freeze_detected", False)
                parsed["garbled_audio_detected"] = True
                parsed["garbled_audio_error_count"] = garbled_audio_errors
                parsed["garbled_audio_error"] = first_garbled_audio_error or "audio_decode_errors"
            elif detected_reason == "silent_audio":
                parsed.setdefault("blank_detected", False)
                parsed.setdefault("freeze_detected", False)
                parsed["silent_audio_detected"] = True
                parsed["silent_audio_duration_secs"] = round(detected_duration, 3)
                parsed["silent_audio_noise_db"] = int(config.get("silent_audio_noise_db", DEFAULT_CONFIG["silent_audio_noise_db"]))
            if viewer_left:
                parsed["viewer_left"] = True
            if stopped:
                parsed["stopped"] = True
            return parsed
        finally:
            if process.poll() is None:
                process.kill()
