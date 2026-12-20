"""Shared Shadow Monitor defaults and value helpers.

The service owns all mutable state. These definitions are also re-exported by
the facade for callers that import configuration defaults from there.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger("apps.stream.shadow_blank_monitor_service")

LOOP_SWITCH_REQUIRES_PRE_PROBE = True
LOOP_PENDING_PROBE_OK_MISS_TOLERANCE = 1

AGGREGATE_ONLY_VIEWER_GRACE_SECONDS = 2.0

NO_DECODABLE_FRAME_ERROR_PATTERNS = (
    "could not find codec parameters",
    "unspecified size",
    "output file does not contain any stream",
    "cannot determine format of input stream",
    "invalid data found",
    "no decodable frames",
    "no frame could be decoded",
    "no decoded video frames",
)
FFMPEG_FRAME_RE = re.compile(r"\bframe=\s*(?P<frames>\d+)")

SILENCE_START_RE = re.compile(r"silence_start:\s*(?P<start>\d+(?:\.\d+)?)")
SILENCE_END_RE = re.compile(r"silence_end:\s*(?P<end>\d+(?:\.\d+)?)")
SILENCE_DURATION_RE = re.compile(r"silence_duration:\s*(?P<duration>\d+(?:\.\d+)?)")

PROXY_OUTPUT_FORMAT_ALIASES = {
    "fmp4": "fmp4",
    "mp4": "fmp4",
    "mpegts": "mpegts",
    "ts": "mpegts",
    "hls": "hls",
    "m3u8": "hls",
}
SHADOW_WATCHER_USER_AGENT_MARKER = "StreamFlow-Shadow-Blank-Monitor/1.0"
DEFAULT_WATCHER_USER_AGENT = f"TiviMate/5.1.6 {SHADOW_WATCHER_USER_AGENT_MARKER}"
POST_SWITCH_STATUS_SETTLE_SECONDS = 15
PROBE_CLIENT_RELEASE_POLL_SECONDS = 0.5
PROBE_CLIENT_RELEASE_STABLE_POLLS = 2
PROBE_CLIENT_RELEASE_TIMEOUT_SECONDS = 30.0
CONFIG_REVISION_KEY = "config_revision"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "dry_run": False,
    "watch_mode": "continuous",
    "poll_interval_seconds": 5,
    "watch_gap_seconds": 1,
    "probe_duration_seconds": 60,
    "blank_min_duration_seconds": 2.0,
    "blank_pixel_threshold": 0.10,
    "blank_ratio_threshold": 0.80,
    "freeze_detection_enabled": True,
    "freeze_min_duration_seconds": 5.0,
    "freeze_noise_threshold": 0.001,
    "freeze_ratio_threshold": 0.80,
    "no_decodable_frames_detection_enabled": True,
    "no_decodable_frames_min_duration_seconds": 10.0,
    "garbled_audio_detection_enabled": False,
    "garbled_audio_error_threshold": 3,
    "silent_audio_detection_enabled": False,
    "silent_audio_min_duration_seconds": 10.0,
    "silent_audio_noise_db": -50,
    "offline_image_detection_enabled": False,
    "offline_image_reference_hashes": [],
    "offline_image_hash_threshold": 4,
    "offline_image_capture_offset_seconds": 3,
    "loop_detection_enabled": False,
    "loop_probe_duration_seconds": 360,
    "persistent_watcher_enabled": False,
    "continuous_probe_interval_seconds": 120,
    "next_stream_pre_probe_enabled": False,
    "next_stream_pre_probe_duration_seconds": 8,
    "demote_faulty_stream_on_switch": False,
    "confirmation_count": 2,
    "channel_cooldown_seconds": 300,
    "viewer_left_grace_seconds": 5,
    "max_switches_per_hour": 3,
    "max_concurrent_watchers": 2,
    "skip_during_quality_check": False,
    "watcher_user_agent": DEFAULT_WATCHER_USER_AGENT,
    "watcher_api_key": "",
    "included_channel_ids": [],
    "included_channel_uuids": [],
    "excluded_channel_ids": [],
    "excluded_channel_uuids": [],
}

MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS = {
    "blank",
    "freeze",
    "solid_color",
    "offline_image",
    "garbled_audio",
    "silent_audio",
    "loop",
}

VIDEO_FAULT_CONFIRMATION_REASONS = {
    "blank",
    "freeze",
    "solid_color",
}
VIDEO_FAULT_CONFIRMATION_KEY = "video_fault"

PRE_PROBE_METRICS = {
    "preprobe_attempted",
    "preprobe_success",
    "preprobe_rejected_media_fault",
    "preprobe_skipped_provider_limit",
    "preprobe_skipped_profile_limit",
    "preprobe_skipped_missing_url",
    "preprobe_timeout",
    "switch_prevented_by_preprobe",
}


def _ref(kind: str, value: Any) -> str:
    if value is None:
        return f"{kind}-unknown"
    digest = hashlib.sha256(f"{kind}:{value}".encode("utf-8")).hexdigest()[:12]
    return f"{kind}-{digest}"


def _coerce_list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def _coerce_int_set(value: Any) -> set[int]:
    items: set[int] = set()
    for item in _coerce_list(value):
        try:
            items.add(int(item))
        except (TypeError, ValueError):
            continue
    return items


def _coerce_text_set(value: Any) -> set[str]:
    items: set[str] = set()
    for item in _coerce_list(value):
        text = str(item).strip()
        if text:
            items.add(text)
    return items
