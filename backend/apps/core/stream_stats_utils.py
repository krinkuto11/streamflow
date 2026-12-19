#!/usr/bin/env python3
"""
Stream Statistics Utilities for StreamFlow.

This module provides centralized utilities for handling stream statistics
consistently across all parts of the application. It ensures that:
1. Field names are standardized (ffmpeg_output_bitrate, source_fps, resolution)
2. Formatting is consistent (bitrate in kbps/Mbps, FPS with 'fps' suffix)
3. Data extraction works the same way everywhere

This eliminates inconsistencies where different parts of the code used different
field names or formatting approaches.
"""

import re
from typing import Dict, Any, Optional, Tuple, List
from collections import Counter


class DeadStreamResult(tuple):
    """Tuple-compatible dead-stream result with optional detail metadata."""

    def __new__(
        cls,
        is_dead: bool,
        reason: str,
        reason_detail: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        obj = super().__new__(cls, (is_dead, reason))
        obj.reason_detail = reason_detail or reason
        obj.details = details or {}
        return obj

    @property
    def is_dead(self) -> bool:
        return self[0]

    @property
    def reason(self) -> str:
        return self[1]

    def __bool__(self) -> bool:
        return bool(self.is_dead)

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, bool):
            return self.is_dead == other
        return super().__eq__(other)


def parse_bitrate_value(bitrate_raw) -> Optional[float]:
    """Parse bitrate from various formats to kbps.
    
    Handles formats like:
    - "1234 kbps"
    - "1234.5"
    - "1.2 Mbps"
    - "1234"
    - 1234 (int/float)
    - None
    
    Args:
        bitrate_raw: Raw bitrate value in various formats
        
    Returns:
        Bitrate in kbps as float, or None if parsing fails or value is missing
    """
    if bitrate_raw is None or bitrate_raw == '':
        return None
    
    try:
        # If it's already a number
        if isinstance(bitrate_raw, (int, float)):
            return float(bitrate_raw) if bitrate_raw >= 0 else None
        
        # If it's a string, parse it
        if isinstance(bitrate_raw, str):
            bitrate_str = bitrate_raw.strip().lower()
            
            # Use regex to extract numeric value (handles single decimal point correctly)
            # Try Mbps first (convert to kbps)
            if 'mbps' in bitrate_str or 'mb/s' in bitrate_str:
                match = re.search(r'(\d+\.?\d*)', bitrate_str)
                if match:
                    value = float(match.group(1))
                    return value * 1000  # Convert Mbps to kbps
            
            # Try kbps or kb/s
            if 'kbps' in bitrate_str or 'kb/s' in bitrate_str:
                match = re.search(r'(\d+\.?\d*)', bitrate_str)
                if match:
                    return float(match.group(1))
            
            # Try plain number (assume kbps)
            match = re.search(r'(\d+\.?\d*)', bitrate_str)
            if match:
                value = float(match.group(1))
                return value if value >= 0 else None
    except (ValueError, TypeError, AttributeError):
        pass
    
    return None


def format_bitrate(bitrate_kbps: Optional[float]) -> str:
    """Format bitrate for display.
    
    Args:
        bitrate_kbps: Bitrate in kbps (float or None)
        
    Returns:
        Formatted string like "1234 kbps" or "1.2 Mbps" or "N/A"
    """
    if bitrate_kbps is None or bitrate_kbps <= 0:
        return 'N/A'
    
    # If over 1000 kbps, show in Mbps
    if bitrate_kbps >= 1000:
        return f"{bitrate_kbps / 1000:.1f} Mbps"
    
    return f"{bitrate_kbps:.0f} kbps"


def parse_fps_value(fps_raw) -> Optional[float]:
    """Parse FPS from various formats.
    
    Handles formats like:
    - "25 fps"
    - "25.0"
    - "25"
    - 25 (int/float)
    - None
    
    Args:
        fps_raw: Raw FPS value in various formats
        
    Returns:
        FPS as float, or None if parsing fails or value is invalid
    """
    if not fps_raw:
        return None
    
    try:
        # If it's already a number
        if isinstance(fps_raw, (int, float)):
            return float(fps_raw) if fps_raw > 0 else None
        
        # If it's a string, parse it
        if isinstance(fps_raw, str):
            fps_str = fps_raw.strip().lower()
            
            # Use regex to extract numeric value (handles single decimal point correctly)
            match = re.search(r'(\d+\.?\d*)', fps_str)
            if match:
                value = float(match.group(1))
                return value if value > 0 else None
    except (ValueError, TypeError, AttributeError):
        pass
    
    return None


def format_fps(fps: Optional[float]) -> str:
    """Format FPS for display.
    
    Note: Uses 1 decimal place formatting, which will round values like 29.97 to 30.0.
    This is intentional for cleaner display, as sub-decimal precision is rarely needed.
    
    Args:
        fps: FPS value (float or None)
        
    Returns:
        Formatted string like "25.0 fps" or "N/A"
    """
    if fps is None or fps <= 0:
        return 'N/A'
    
    return f"{fps:.1f} fps"


def _coerce_bool(value: Any) -> bool:
    """Interpret common stored boolean values without treating 'false' as truthy."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'true', '1', 'yes', 'on'}
    return bool(value)


def normalize_resolution(resolution: Any) -> str:
    """Normalize resolution to standard format.
    
    Important: This function preserves "0x0" and partial zero resolutions (e.g., "1920x0")
    for dead stream detection. These are technically valid resolution formats but indicate
    dead/broken streams. The is_stream_dead() function depends on this behavior.
    
    Args:
        resolution: Resolution in various formats (str, None, etc.)
        
    Returns:
        Normalized resolution string like "1920x1080", "0x0", or "N/A"
    """
    if not resolution or resolution in ['Unknown', 'N/A', None]:
        return 'N/A'
    
    # Already a string in correct format (including "0x0" for dead stream detection)
    if isinstance(resolution, str):
        value = resolution.strip().lower().replace(' ', '')
        # Accept both 'x' and uppercase 'X' separators.
        if 'x' in value:
            return value
    
    return 'N/A'


def extract_stream_stats(stream_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract and normalize stream statistics from stream data.
    
    This function handles the various ways stream stats might be stored:
    - In 'stream_stats' field (from UDI/Dispatcharr)
    - As direct fields on the stream object (from stream_check_utils)
    - As JSON string that needs parsing
    
    Args:
        stream_data: Stream data dictionary that may contain stream_stats
        
    Returns:
        Normalized dictionary with standardized field names:
        - resolution: str (e.g., "1920x1080" or "N/A")
        - fps: float or None
        - bitrate_kbps: float or None
        - video_codec: str (e.g., "h264" or "N/A")
        - audio_codec: str (e.g., "aac" or "N/A")
        - pixel_format: str or None
        - audio_sample_rate: int or None
        - audio_channels: int or None
        - channel_layout: str or None
        - audio_bitrate: int or None
    """
    import json
    
    result = {
        'resolution': 'N/A',
        'fps': None,
        'bitrate_kbps': None,
        'video_codec': 'N/A',
        'audio_codec': 'N/A',
        'hdr_format': None,
        'pixel_format': None,
        'audio_sample_rate': None,
        'audio_channels': None,
        'channel_layout': None,
        'audio_bitrate': None
    }
    
    # Try to get stream_stats from various locations
    stream_stats = None
    
    # Check if stream_stats exists as a field
    if 'stream_stats' in stream_data:
        stream_stats = stream_data['stream_stats']
        
        # Handle case where stream_stats is None
        if stream_stats is None:
            stream_stats = {}
        
        # Handle case where stream_stats is a JSON string
        elif isinstance(stream_stats, str):
            try:
                stream_stats = json.loads(stream_stats)
                if stream_stats is None:
                    stream_stats = {}
            except json.JSONDecodeError:
                stream_stats = {}
    
    # If stream_stats exists and is a dict, extract from it
    if stream_stats and isinstance(stream_stats, dict):
        # Resolution - prefer canonical field, then legacy width/height pair.
        resolution_value = stream_stats.get('resolution')
        if not resolution_value and stream_stats.get('resolution_width') and stream_stats.get('resolution_height'):
            resolution_value = f"{stream_stats.get('resolution_width')}x{stream_stats.get('resolution_height')}"
        result['resolution'] = normalize_resolution(resolution_value)
        
        # FPS - use source_fps (standard), then fps fallback.
        result['fps'] = parse_fps_value(stream_stats.get('source_fps'))
        if result['fps'] is None:
            result['fps'] = parse_fps_value(stream_stats.get('fps'))
        
        # Bitrate - use ffmpeg_output_bitrate (standard), then common legacy aliases.
        result['bitrate_kbps'] = parse_bitrate_value(stream_stats.get('ffmpeg_output_bitrate'))
        if result['bitrate_kbps'] is None:
            result['bitrate_kbps'] = parse_bitrate_value(stream_stats.get('bitrate_kbps'))
        if result['bitrate_kbps'] is None:
            result['bitrate_kbps'] = parse_bitrate_value(stream_stats.get('bitrate'))
        
        # Codecs
        video_codec_value = stream_stats.get('video_codec') or stream_stats.get('codec')
        result['video_codec'] = video_codec_value or 'N/A'
        result['audio_codec'] = stream_stats.get('audio_codec', 'N/A') or 'N/A'
        
        # HDR Format
        result['hdr_format'] = stream_stats.get('hdr_format')

        # Enriched stats
        result['pixel_format'] = stream_stats.get('pixel_format')
        result['audio_sample_rate'] = stream_stats.get('audio_sample_rate')
        result['audio_channels'] = stream_stats.get('audio_channels')
        result['channel_layout'] = stream_stats.get('channel_layout')
        result['audio_bitrate'] = stream_stats.get('audio_bitrate')
    
    # Fallback: check if fields are directly on stream_data (e.g., from analyze_stream)
    if result['resolution'] == 'N/A' and 'resolution' in stream_data:
        result['resolution'] = normalize_resolution(stream_data.get('resolution'))
    if (
        result['resolution'] == 'N/A'
        and stream_data.get('resolution_width')
        and stream_data.get('resolution_height')
    ):
        result['resolution'] = normalize_resolution(
            f"{stream_data.get('resolution_width')}x{stream_data.get('resolution_height')}"
        )
    
    if result['fps'] is None and 'fps' in stream_data:
        result['fps'] = parse_fps_value(stream_data.get('fps'))
    if result['fps'] is None and 'source_fps' in stream_data:
        result['fps'] = parse_fps_value(stream_data.get('source_fps'))
    
    if result['bitrate_kbps'] is None and 'bitrate_kbps' in stream_data:
        result['bitrate_kbps'] = parse_bitrate_value(stream_data.get('bitrate_kbps'))
    if result['bitrate_kbps'] is None and 'ffmpeg_output_bitrate' in stream_data:
        result['bitrate_kbps'] = parse_bitrate_value(stream_data.get('ffmpeg_output_bitrate'))
    if result['bitrate_kbps'] is None and 'bitrate' in stream_data:
        result['bitrate_kbps'] = parse_bitrate_value(stream_data.get('bitrate'))
    
    if result['video_codec'] == 'N/A' and 'video_codec' in stream_data:
        result['video_codec'] = stream_data.get('video_codec', 'N/A') or 'N/A'
    if result['video_codec'] == 'N/A' and 'codec' in stream_data:
        result['video_codec'] = stream_data.get('codec', 'N/A') or 'N/A'
    
    if result['audio_codec'] == 'N/A' and 'audio_codec' in stream_data:
        result['audio_codec'] = stream_data.get('audio_codec', 'N/A') or 'N/A'
        
    if result['hdr_format'] is None and 'hdr_format' in stream_data:
        result['hdr_format'] = stream_data.get('hdr_format')

    if result['pixel_format'] is None and 'pixel_format' in stream_data:
        result['pixel_format'] = stream_data.get('pixel_format')

    if result['audio_sample_rate'] is None and 'audio_sample_rate' in stream_data:
        result['audio_sample_rate'] = stream_data.get('audio_sample_rate')

    if result['audio_channels'] is None and 'audio_channels' in stream_data:
        result['audio_channels'] = stream_data.get('audio_channels')

    if result['channel_layout'] is None and 'channel_layout' in stream_data:
        result['channel_layout'] = stream_data.get('channel_layout')

    if result['audio_bitrate'] is None and 'audio_bitrate' in stream_data:
        result['audio_bitrate'] = stream_data.get('audio_bitrate')

    # A preserved Dispatcharr bitrate is historical ranking evidence only when
    # the latest probe explicitly reports an incomplete measurement. Never
    # surface that cached value as the current bitrate in generic readers.
    incomplete_sources = [stream_data]
    if isinstance(stream_stats, dict):
        incomplete_sources.insert(0, stream_stats)
    if any(
        bool(source.get('measurement_incomplete'))
        and source.get('measurement_incomplete_reason') in {
            'missing_bitrate',
            'missing_bitrate_after_recheck',
        }
        for source in incomplete_sources
        if isinstance(source, dict)
    ):
        result['bitrate_kbps'] = None
    
    return result


def format_stream_stats_for_display(stream_stats: Dict[str, Any]) -> Dict[str, str]:
    """Format stream statistics for display in UI.
    
    Args:
        stream_stats: Dictionary with extracted stream stats (from extract_stream_stats)
        
    Returns:
        Dictionary with formatted strings ready for display:
        - resolution: str (e.g., "1920x1080" or "N/A")
        - fps: str (e.g., "25.0 fps" or "N/A")
        - bitrate: str (e.g., "5000 kbps" or "5.0 Mbps" or "N/A")
        - video_codec: str (e.g., "h264" or "N/A")
        - audio_codec: str (e.g., "aac" or "N/A")
    """
    return {
        'resolution': stream_stats.get('resolution', 'N/A'),
        'fps': format_fps(stream_stats.get('fps')),
        'bitrate': format_bitrate(stream_stats.get('bitrate_kbps')),
        'video_codec': stream_stats.get('video_codec', 'N/A'),
        'audio_codec': stream_stats.get('audio_codec', 'N/A')
    }


def calculate_channel_averages(streams: list, dead_stream_ids: set = None) -> Dict[str, str]:
    """Calculate channel-level average statistics from multiple streams.
    
    Args:
        streams: List of stream dictionaries (with stream_stats or direct fields)
        dead_stream_ids: Optional set of stream IDs to exclude from averages
        
    Returns:
        Dictionary with formatted average statistics:
        - avg_resolution: str (most common resolution or "N/A")
        - avg_bitrate: str (formatted average bitrate or "N/A")
        - avg_fps: str (formatted average FPS or "N/A")
    """
    if dead_stream_ids is None:
        dead_stream_ids = set()
    
    resolutions_for_avg = []
    bitrates_for_avg = []
    fps_for_avg = []
    
    for stream in streams:
        # Skip dead streams from averages
        stream_id = stream.get('stream_id') or stream.get('id')
        if stream_id in dead_stream_ids:
            continue
        
        # Extract stats using centralized utility
        stats = extract_stream_stats(stream)
        
        if stats['resolution'] != 'N/A':
            resolutions_for_avg.append(stats['resolution'])
        
        if stats['bitrate_kbps'] and stats['bitrate_kbps'] > 0:
            bitrates_for_avg.append(stats['bitrate_kbps'])
        
        if stats['fps'] and stats['fps'] > 0:
            fps_for_avg.append(stats['fps'])
    
    # Calculate averages
    avg_resolution = 'N/A'
    if resolutions_for_avg:
        resolution_counts = Counter(resolutions_for_avg)
        avg_resolution = resolution_counts.most_common(1)[0][0]
    
    avg_bitrate = 'N/A'
    if bitrates_for_avg:
        avg_bitrate_kbps = sum(bitrates_for_avg) / len(bitrates_for_avg)
        avg_bitrate = format_bitrate(avg_bitrate_kbps)
    
    avg_fps = 'N/A'
    if fps_for_avg:
        avg_fps = format_fps(sum(fps_for_avg) / len(fps_for_avg))
    
    return {
        'avg_resolution': avg_resolution,
        'avg_bitrate': avg_bitrate,
        'avg_fps': avg_fps
    }


def _compact_context(values: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in values.items() if value not in (None, '', [], {})}


def _analysis_failure_context(stream_data: Dict[str, Any]) -> Dict[str, Any]:
    return _compact_context({
        'elapsed_seconds': stream_data.get('elapsed_seconds', stream_data.get('elapsed_time')),
        'timeout_seconds': stream_data.get(
            'timeout_seconds',
            stream_data.get('analysis_timeout_seconds', stream_data.get('timeout')),
        ),
        'operation_timeout_seconds': stream_data.get('operation_timeout_seconds'),
        'ffmpeg_duration_seconds': stream_data.get(
            'ffmpeg_duration_seconds',
            stream_data.get('ffmpeg_duration'),
        ),
        'startup_buffer_seconds': stream_data.get(
            'startup_buffer_seconds',
            stream_data.get('stream_startup_buffer'),
        ),
        'attempt': stream_data.get('attempt'),
        'attempts': stream_data.get('attempts'),
        'max_attempts': stream_data.get('max_attempts'),
        'stage': stream_data.get('stage'),
        'message': stream_data.get('error_message') or stream_data.get('message'),
        'error': stream_data.get('error'),
    })


def is_stream_dead(stream_data: Dict[str, Any], config: Dict[str, Any] = None) -> DeadStreamResult:
    """Check if a stream should be considered dead based on its statistics.
    
    A stream is dead if:
    - It exited early on all attempts without completing the probe window (Reason: 'unstable')
    - The quality probe identified a mostly blank video window and blank-as-dead
      handling is enabled (Reason: 'blank')
    - The quality probe identified a mostly frozen video window and freeze-as-dead
      handling is enabled (Reason: 'freeze')
    - Resolution is '0x0' or contains 0 in width or height (Reason: 'offline')
    - Bitrate is explicitly 0 (Reason: 'offline'); missing bitrate is unknown
    - Falls below configured minimum thresholds (Reason: 'low_quality')
    - Has video but no audio track while require_audio_track is enabled
      (Reason: 'low_quality')
    
    Args:
        stream_data: Stream data dictionary (can contain stream_stats or direct fields)
        config: Optional configuration dictionary with thresholds:
                - min_resolution_width: Minimum width in pixels (default: 0 = no check)
                - min_resolution_height: Minimum height in pixels (default: 0 = no check)
                - min_bitrate_kbps: Minimum bitrate in kbps (default: 0 = no check)
                - min_score: Minimum score 0-100 (default: 0 = no check)
                - treat_blank_as_dead: Whether detected blank screens count as dead
                  (default: True for backwards compatibility)
                - treat_freeze_as_dead: Whether detected frozen pictures count as dead
                  (default: True for backwards compatibility)
                - require_audio_track: Whether a stream with video but no audio
                  track counts as low quality (default: False)
        
    Returns:
        Tuple of (bool, str): (is_dead, reason)
        Reasons: 'unstable' (exited early), 'blank' (blank screen),
                 'freeze' (frozen picture), 'offline' (truly dead),
                 'low_quality' (below thresholds), 'none' (not dead)
    """
    # ── Early-exit / instability check ───────────────────────────────────────
    # A stream that never completed the probe window on any attempt is
    # unreliable regardless of the quality data it returned.  The partial
    # metrics (bitrate, resolution) are not representative of sustained
    # delivery and should not be scored.
    #
    # elapsed_time and ffmpeg_duration are set by analyze_stream() and flow
    # through the analyzed dict.  If they are absent (e.g. cached streams or
    # legacy callers) the check is skipped safely.
    status = str(stream_data.get('status') or '').strip().lower()
    if status in {'timeout', 'stream_timeout', 'probe_timeout'}:
        return DeadStreamResult(
            True,
            'offline',
            'stream_timeout',
            _analysis_failure_context(stream_data),
        )
    if status in {'error', 'failed'}:
        return DeadStreamResult(
            True,
            'offline',
            'error',
            _analysis_failure_context(stream_data),
        )

    from apps.core.probe_completion import probe_exit_failed, probe_window_completion
    if probe_exit_failed(stream_data):
        return DeadStreamResult(True, 'offline', 'error', _analysis_failure_context(stream_data))
    completed, basis = probe_window_completion(
        stream_data, (config or {}).get('minimum_probe_completion_percent'),
    )
    if not completed:
        return DeadStreamResult(
            True,
            'unstable',
            'probe_exited_early',
            {
                'actual_seconds': stream_data.get('elapsed_time'),
                'expected_seconds': stream_data.get('ffmpeg_duration'),
                'media_seconds': stream_data.get('probe_media_seconds'),
                'minimum_completion_percent': (config or {}).get(
                    'minimum_probe_completion_percent',
                    stream_data.get('minimum_probe_completion_percent', 80),
                ),
                'completion_basis': basis,
            },
        )

    stream_stats = stream_data.get('stream_stats')
    if isinstance(stream_stats, str):
        try:
            import json
            stream_stats = json.loads(stream_stats) or {}
        except Exception:
            stream_stats = {}
    if not isinstance(stream_stats, dict):
        stream_stats = {}

    blank_probe_ran = stream_data.get('blank_probe_ran', stream_stats.get('blank_probe_ran'))
    blank_detected = stream_data.get('blank_detected', stream_stats.get('blank_detected'))
    treat_blank_as_dead = True if config is None else config.get('treat_blank_as_dead', True)
    if _coerce_bool(treat_blank_as_dead) and _coerce_bool(blank_probe_ran) and _coerce_bool(blank_detected):
        return DeadStreamResult(
            True,
            'blank',
            'blank_detected',
            {
                'blank_ratio': stream_data.get('blank_ratio', stream_stats.get('blank_ratio')),
                'blank_duration_secs': stream_data.get(
                    'blank_duration_secs',
                    stream_stats.get('blank_duration_secs'),
                ),
            },
        )

    freeze_probe_ran = stream_data.get('freeze_probe_ran', stream_stats.get('freeze_probe_ran'))
    freeze_detected = stream_data.get('freeze_detected', stream_stats.get('freeze_detected'))
    treat_freeze_as_dead = True if config is None else config.get('treat_freeze_as_dead', True)
    if _coerce_bool(treat_freeze_as_dead) and _coerce_bool(freeze_probe_ran) and _coerce_bool(freeze_detected):
        return DeadStreamResult(
            True,
            'freeze',
            'freeze_detected',
            {
                'freeze_ratio': stream_data.get('freeze_ratio', stream_stats.get('freeze_ratio')),
                'freeze_duration_secs': stream_data.get(
                    'freeze_duration_secs',
                    stream_stats.get('freeze_duration_secs'),
                ),
            },
        )

    # Extract normalized stats
    stats = extract_stream_stats(stream_data)
    
    # Check resolution
    resolution = stats['resolution']
    if resolution and resolution != 'N/A':
        # Check if resolution is exactly 0x0
        if resolution == '0x0':
            return DeadStreamResult(True, 'offline', 'zero_resolution', {'actual': resolution})
        # Check if width or height is 0 (e.g., "0x1080" or "1920x0")
        if 'x' in resolution:
            try:
                parts = resolution.split('x')
                if len(parts) == 2:
                    width, height = int(parts[0]), int(parts[1])
                    if width == 0 or height == 0:
                        return DeadStreamResult(
                            True,
                            'offline',
                            'zero_resolution_dimension',
                            {'actual_width': width, 'actual_height': height},
                        )
                    
                    # Check against configured minimum thresholds if provided
                    if config:
                        min_width = config.get('min_resolution_width', 0)
                        min_height = config.get('min_resolution_height', 0)
                        if min_width > 0 and width < min_width:
                            return DeadStreamResult(
                                True,
                                'low_quality',
                                'resolution_width_below_threshold',
                                {'actual': width, 'threshold': min_width},
                            )
                        if min_height > 0 and height < min_height:
                            return DeadStreamResult(
                                True,
                                'low_quality',
                                'resolution_height_below_threshold',
                                {'actual': height, 'threshold': min_height},
                            )
            except (ValueError, IndexError):
                pass
    
    # Check bitrate
    bitrate = stats['bitrate_kbps']
    # Refined logic: only mark as dead if bitrate is explicitly 0, not just missing (None)
    if isinstance(bitrate, (int, float)) and bitrate == 0:
        return DeadStreamResult(True, 'offline', 'zero_bitrate', {'actual': bitrate})
    
    # Check against configured minimum bitrate if provided
    if config and bitrate:
        min_bitrate = config.get('min_bitrate_kbps', 0)
        if min_bitrate > 0 and bitrate < min_bitrate:
            return DeadStreamResult(
                True,
                'low_quality',
                'bitrate_below_threshold',
                {'actual': bitrate, 'threshold': min_bitrate},
            )
    
    # Check against configured minimum FPS if provided
    fps = stats['fps']
    if config and fps is not None:
        min_fps = config.get('min_fps', 0)
        if min_fps > 0 and fps < min_fps:
            return DeadStreamResult(
                True,
                'low_quality',
                'fps_below_threshold',
                {'actual': fps, 'threshold': min_fps},
            )
    
    # Check against configured minimum score if provided
    if config:
        min_score = config.get('min_score', 0)
        if min_score > 0:
            # Get score from stream_data if available
            score = stream_data.get('score', 0)
            if isinstance(score, (int, float)) and score < min_score:
                return DeadStreamResult(
                    True,
                    'low_quality',
                    'score_below_threshold',
                    {'actual': score, 'threshold': min_score},
                )
    
    # Optional: a stream that decodes video but carries no audio track is
    # classed as low quality. Players that open such a stream usually set up
    # no audio output and stay silent even after a later switch to a stream
    # that has audio, so it should not sit at the top of the channel.
    if config and _coerce_bool(config.get('require_audio_track', False)):
        if _has_video_without_audio(stream_data, stats, stream_stats):
            return DeadStreamResult(
                True,
                'low_quality',
                'no_audio_track',
                {'video_codec': stats.get('video_codec')},
            )

    return DeadStreamResult(False, 'none')


_MISSING_CODEC_VALUES = {'', 'n/a', 'none', 'null', 'unknown'}


def _has_video_without_audio(
    stream_data: Dict[str, Any],
    stats: Dict[str, Any],
    raw_stats: Optional[Dict[str, Any]],
) -> bool:
    """True only when a measurement found video and explicitly found no audio.

    Relies on the probe's explicit ``audio_stream_present`` flag, never on a
    missing or unrecognised codec name: older stats without the flag, failed
    probes and partial data are all treated as unknown.
    """
    if 'audio_stream_present' in stream_data:
        present = stream_data.get('audio_stream_present')
    else:
        present = (raw_stats or {}).get('audio_stream_present')
    if present is not False:
        return False
    video = str(stats.get('video_codec') or '').strip().lower()
    return video not in _MISSING_CODEC_VALUES
