"""Active-viewer shadow blank monitor.

This service watches only channels that already have real active clients.  It
probes the channel proxy URL, never a provider stream URL, so an already-active
channel should receive only one extra local downstream client during a probe.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from apps.config.dispatcharr_config import get_dispatcharr_config
from apps.core.api_utils import change_channel_stream
from apps.core.atomic_json import atomic_write_json, load_json_with_backup
from apps.core.dispatcharr_gate import gate
from apps.core.exceptions import ConflictError, ValidationError
from apps.core.logging_config import setup_logging
from apps.core.secret_sources import external_secret_source, read_external_secret
from apps.stream.stream_check_utils import (
    _parse_blank_detection,
    _parse_ffmpeg_progress_time,
    _parse_freeze_detection,
    _probe_stream_for_loops,
)
from apps.stream.proxy_probe_session import ProxyProbeSession, with_proxy_session
from apps.udi import get_udi_manager
# Re-export defaults and constants used by integrations of the original service.
from apps.stream.shadow.common import (
    AGGREGATE_ONLY_VIEWER_GRACE_SECONDS,
    CONFIG_REVISION_KEY,
    DEFAULT_CONFIG,
    DEFAULT_WATCHER_USER_AGENT,
    FFMPEG_FRAME_RE,
    LOOP_PENDING_PROBE_OK_MISS_TOLERANCE,
    LOOP_SWITCH_REQUIRES_PRE_PROBE,
    MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS,
    NO_DECODABLE_FRAME_ERROR_PATTERNS,
    POST_SWITCH_STATUS_SETTLE_SECONDS,
    PRE_PROBE_METRICS,
    PROBE_CLIENT_RELEASE_POLL_SECONDS,
    PROBE_CLIENT_RELEASE_STABLE_POLLS,
    PROBE_CLIENT_RELEASE_TIMEOUT_SECONDS,
    PROXY_OUTPUT_FORMAT_ALIASES,
    SHADOW_WATCHER_USER_AGENT_MARKER,
    SILENCE_DURATION_RE,
    SILENCE_END_RE,
    SILENCE_START_RE,
    VIDEO_FAULT_CONFIRMATION_KEY,
    VIDEO_FAULT_CONFIRMATION_REASONS,
    _coerce_int_set,
    _coerce_list,
    _coerce_text_set,
    _ref,
)
from apps.stream.shadow.discovery import ShadowDiscoveryMixin
from apps.stream.shadow.probes import ShadowProbeMixin
from apps.stream.shadow.recovery import ShadowRecoveryMixin

logger = setup_logging(__name__)

CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/app/data"))
CONFIG_FILE = CONFIG_DIR / "shadow_blank_monitor_config.json"
SAFETY_STATE_FILE = CONFIG_DIR / "shadow_blank_monitor_safety_state.json"
SAFETY_STATE_VERSION = 1
MAX_EVENTS = 100
CONTINUOUS_LOOP_PROBE_SLICE_MIN_SECONDS = 30.0
WATCHER_API_KEY_REQUIRED_CODE = "watcher_api_key_required"
WATCHER_API_KEY_REQUIRED_MESSAGE = "Watcher API Key is required before Shadow Monitor can start."
SHADOW_MONITOR_LOOP_ERROR_MESSAGE = "Shadow monitor loop failed; see server logs."
SHADOW_MONITOR_SCAN_ERROR_MESSAGE = "Shadow monitor scan failed; see server logs."
SHADOW_MONITOR_START_ERROR_MESSAGE = "Shadow monitor worker failed to start; see server logs."
ENTROPY_FRAME_RE = re.compile(r"frame:\s*(?P<frame>\d+)")
ENTROPY_VALUE_RE = re.compile(
    r"lavfi\.entropy\.normalized_entropy\.normal\.(?P<plane>[YUV])=(?P<value>\d+(?:\.\d+)?)"
)
SOLID_COLOR_ENTROPY_THRESHOLD = 0.02
SOLID_COLOR_MIN_SAMPLES = 3
SOLID_COLOR_SAMPLE_RATIO_THRESHOLD = 0.80
OFFLINE_IMAGE_PHASH_RE = re.compile(r"^[0-9a-f]{16}$")
AUDIO_MISSING_PATTERNS = (
    "matches no streams",
    "stream specifier",
    "no audio stream",
)
AUDIO_ERROR_PATTERNS = (
    "error while decoding stream",
    "audio decoding failed",
    "audio decode error",
    "invalid audio",
    "corrupt audio",
)
AUDIO_DECODER_RE = re.compile(r"^\[(?:aac|ac3|eac3|mp2|mp3float|opus|vorbis|flac|truehd|dca)\s+@")
AUDIO_DECODER_ERROR_PATTERNS = (
    "channel element",
    "audible artifact",
    "clipped noise gain",
    "input buffer exhausted",
    "error decoding",
    "decode error",
    "invalid",
    "not allocated",
)
FFMPEG_STREAM_AUDIO_RE = re.compile(r"^\s*Stream #\d+:\d+(?:\[[^\]]+\])?(?:\([^)]+\))?:\s*Audio:", re.IGNORECASE)
FFMPEG_STREAM_VIDEO_RE = re.compile(r"^\s*Stream #\d+:\d+(?:\[[^\]]+\])?(?:\([^)]+\))?:\s*Video:", re.IGNORECASE)
FFMPEG_STREAM_MAPPING_RE = re.compile(r"^\s*Stream mapping:", re.IGNORECASE)
FFMPEG_ZERO_AUDIO_SUMMARY_RE = re.compile(r"\baudio:\s*0KiB\b", re.IGNORECASE)


class ShadowConfigConflictError(ConflictError):
    """Raised when a Shadow config compare-and-swap precondition is stale."""

    def __init__(self, expected_revision: int, current_config: Dict[str, Any]) -> None:
        super().__init__(
            "Shadow monitor configuration changed; reload it before saving.",
            error_code="shadow_config_revision_conflict",
            details={
                "expected_config_revision": expected_revision,
                "current_config_revision": current_config.get(CONFIG_REVISION_KEY),
                "current_config": current_config,
            },
        )


class ShadowConfigValidationError(ValidationError):
    """Raised when a Shadow config CAS precondition is malformed."""

    def __init__(self) -> None:
        super().__init__(
            "expected_config_revision must be a non-negative integer",
            error_code="invalid_shadow_config_revision",
        )

CONFIG_KEYS = set(DEFAULT_CONFIG)
WATCH_MODES = {"continuous"}
DETECTION_REASONS = {
    "blank",
    "freeze",
    "solid_color",
    "no_decodable_frames",
    "garbled_audio",
    "silent_audio",
    "offline_image",
    "loop",
}
PENDING_EVENT_REASONS = {
    f"{reason}_pending": reason
    for reason in DETECTION_REASONS
}
DETECTION_MEASUREMENT_KEYS = {
    "blank": ("blank_ratio", "blank_duration_secs"),
    "freeze": ("freeze_ratio", "freeze_duration_secs"),
    "solid_color": (
        "solid_color_duration_secs",
        "solid_color_normalized_entropy_max",
        "solid_color_sample_count",
    ),
    "no_decodable_frames": (
        "no_decodable_frames_duration_secs",
        "no_decodable_frames_error",
    ),
    "garbled_audio": ("garbled_audio_error_count", "garbled_audio_error"),
    "silent_audio": ("silent_audio_duration_secs", "silent_audio_noise_db", "audio_stream_present"),
    "offline_image": ("offline_image_distance", "offline_image_hash"),
    "loop": ("loop_duration_secs", "loop_frames_processed"),
}
DETECTION_THRESHOLD_KEYS = {
    "blank": (
        "blank_min_duration_seconds",
        "blank_ratio_threshold",
        "blank_pixel_threshold",
    ),
    "freeze": (
        "freeze_min_duration_seconds",
        "freeze_ratio_threshold",
        "freeze_noise_threshold",
    ),
    "solid_color": (
        "freeze_min_duration_seconds",
        "freeze_ratio_threshold",
        "freeze_noise_threshold",
    ),
    "no_decodable_frames": ("no_decodable_frames_min_duration_seconds",),
    "garbled_audio": ("garbled_audio_error_threshold",),
    "silent_audio": (
        "silent_audio_min_duration_seconds",
        "silent_audio_noise_db",
    ),
    "offline_image": ("offline_image_hash_threshold",),
    "loop": ("loop_probe_duration_seconds",),
}
SWITCH_EVENT_TYPES = {
    "dry_run_switch",
    "switch_api_completed",
    "switch_success",
    "switch_failed",
    "external_stream_change",
}
PRE_PROBE_EVENT_TYPES = {"pre_probe_unavailable", "pre_probe_rejected"}
GUARD_EVENT_TYPES = {
    "cooldown",
    "loop_pre_probe_required",
    "stale_stream_guard",
    "switch_rate_limited",
    "quality_check_active",
    "watcher_recovery_guard",
    "watcher_recovery_observed",
}

INT_BOUNDS = {
    "poll_interval_seconds": (5, 3600),
    "watch_gap_seconds": (1, 300),
    "probe_duration_seconds": (3, 120),
    "confirmation_count": (1, 5),
    "channel_cooldown_seconds": (30, 86400),
    "viewer_left_grace_seconds": (0, 10),
    "max_switches_per_hour": (1, 20),
    "max_concurrent_watchers": (1, 10),
    "garbled_audio_error_threshold": (1, 20),
    "silent_audio_noise_db": (-90, -20),
    "offline_image_hash_threshold": (0, 20),
    "offline_image_capture_offset_seconds": (0, 30),
    "loop_probe_duration_seconds": (60, 720),
    "continuous_probe_interval_seconds": (30, 600),
    "next_stream_pre_probe_duration_seconds": (3, 60),
}

FLOAT_BOUNDS = {
    "blank_min_duration_seconds": (0.5, 30.0),
    "blank_pixel_threshold": (0.0, 1.0),
    "blank_ratio_threshold": (0.1, 1.0),
    "freeze_min_duration_seconds": (1.0, 120.0),
    "freeze_noise_threshold": (0.0, 1.0),
    "freeze_ratio_threshold": (0.1, 1.0),
    "no_decodable_frames_min_duration_seconds": (3.0, 60.0),
    "silent_audio_min_duration_seconds": (2.0, 60.0),
}


def _coerce_strict_bool(value: Any) -> bool:
    """Parse a boolean setting; strings like "false" or "0" are False."""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return value is True or (type(value) is int and value == 1)


def _coerce_int(value: Any, default: int, bounds: tuple[int, int]) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(bounds[0], min(bounds[1], parsed))


def _coerce_float(value: Any, default: float, bounds: tuple[float, float]) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(bounds[0], min(bounds[1], parsed))


def _offline_image_hashes(value: Any) -> List[str]:
    seen = set()
    hashes: List[str] = []
    for item in _coerce_list(value):
        text = str(item).strip().lower()
        if not text or text in seen:
            continue
        seen.add(text)
        hashes.append(text)
    return hashes


def _valid_offline_image_hashes(value: Any) -> List[str]:
    return [
        item
        for item in _offline_image_hashes(value)
        if OFFLINE_IMAGE_PHASH_RE.match(item)
    ]


def _invalid_offline_image_hashes(value: Any) -> List[str]:
    return [
        item
        for item in _offline_image_hashes(value)
        if not OFFLINE_IMAGE_PHASH_RE.match(item)
    ]


def _offline_image_config_status(config: Dict[str, Any]) -> Dict[str, Any]:
    reference_hashes = _offline_image_hashes(config.get("offline_image_reference_hashes"))
    invalid_count = len(_invalid_offline_image_hashes(reference_hashes))
    valid_count = len(reference_hashes) - invalid_count
    warnings = []
    if config.get("offline_image_detection_enabled") and not reference_hashes:
        warnings.append("missing_reference_hash")
    if invalid_count:
        warnings.append("invalid_reference_hash")
    if config.get("offline_image_detection_enabled") and reference_hashes and valid_count == 0:
        warnings.append("no_valid_reference_hash")
    return {
        "enabled": bool(config.get("offline_image_detection_enabled")),
        "reference_count": len(reference_hashes),
        "valid_reference_count": valid_count,
        "invalid_reference_count": invalid_count,
        "hash_threshold": int(config.get("offline_image_hash_threshold", DEFAULT_CONFIG["offline_image_hash_threshold"])),
        "capture_offset_seconds": int(config.get("offline_image_capture_offset_seconds", DEFAULT_CONFIG["offline_image_capture_offset_seconds"])),
        "warnings": warnings,
    }


def normalize_config(payload: Optional[Dict[str, Any]], current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    if current:
        config.update({key: value for key, value in current.items() if key in CONFIG_KEYS})
    if payload:
        config.update({key: value for key, value in payload.items() if key in CONFIG_KEYS})

    for key, bounds in INT_BOUNDS.items():
        config[key] = _coerce_int(config.get(key), DEFAULT_CONFIG[key], bounds)
    for key, bounds in FLOAT_BOUNDS.items():
        config[key] = _coerce_float(config.get(key), DEFAULT_CONFIG[key], bounds)

    config["enabled"] = bool(config.get("enabled"))
    config["dry_run"] = bool(config.get("dry_run"))
    config["freeze_detection_enabled"] = bool(config.get("freeze_detection_enabled"))
    config["no_decodable_frames_detection_enabled"] = bool(config.get("no_decodable_frames_detection_enabled"))
    config["garbled_audio_detection_enabled"] = bool(config.get("garbled_audio_detection_enabled"))
    config["silent_audio_detection_enabled"] = bool(config.get("silent_audio_detection_enabled"))
    config["offline_image_detection_enabled"] = bool(config.get("offline_image_detection_enabled"))
    config["loop_detection_enabled"] = bool(config.get("loop_detection_enabled"))
    config["persistent_watcher_enabled"] = bool(config.get("persistent_watcher_enabled"))
    config["next_stream_pre_probe_enabled"] = bool(config.get("next_stream_pre_probe_enabled"))
    config["demote_faulty_stream_on_switch"] = _coerce_strict_bool(config.get("demote_faulty_stream_on_switch"))
    config["watch_mode"] = DEFAULT_CONFIG["watch_mode"]
    # The shadow monitor protects active viewers through Dispatcharr's local
    # channel proxy. It should not pause just because quality checks are active.
    config["skip_during_quality_check"] = False
    config["watcher_user_agent"] = str(config.get("watcher_user_agent") or DEFAULT_CONFIG["watcher_user_agent"]).strip()
    config["watcher_api_key"] = str(config.get("watcher_api_key") or "").strip()
    for key in ("included_channel_ids", "excluded_channel_ids"):
        config[key] = list(dict.fromkeys(
            int(item)
            for item in _coerce_list(config.get(key))
            if str(item).strip().isdigit()
        ))
    for key in ("included_channel_uuids", "excluded_channel_uuids"):
        config[key] = list(dict.fromkeys(
            str(item).strip()
            for item in _coerce_list(config.get(key))
            if str(item).strip()
        ))
    config["offline_image_reference_hashes"] = _offline_image_hashes(config.get("offline_image_reference_hashes"))
    return config


def public_config(config: Dict[str, Any]) -> Dict[str, Any]:
    visible = dict(config)
    visible["has_watcher_api_key"] = bool(visible.get("watcher_api_key"))
    visible["watcher_api_key"] = ""
    return visible


def _watcher_configuration_issue(config: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if not str(config.get("watcher_api_key") or "").strip():
        return {
            "code": WATCHER_API_KEY_REQUIRED_CODE,
            "message": WATCHER_API_KEY_REQUIRED_MESSAGE,
        }
    return None


class ShadowBlankMonitorService(ShadowDiscoveryMixin, ShadowProbeMixin, ShadowRecoveryMixin):
    """Own mutable state, lifecycle locks, configuration and media dependencies."""

    # Retain the facade's replaceable bindings for tests and integrations.
    # Components operate on this same instance, including its locks and events.
    @property
    def _shadow_switch_generation(self):
        return gate.generation

    @property
    def _shadow_proxy_session(self):
        return ProxyProbeSession

    @property
    def _shadow_parse_blank_detection(self):
        return _parse_blank_detection

    @property
    def _shadow_parse_freeze_detection(self):
        return _parse_freeze_detection

    @property
    def _shadow_parse_ffmpeg_progress_time(self):
        return _parse_ffmpeg_progress_time

    def __init__(
        self,
        *,
        config_file: Path = CONFIG_FILE,
        safety_state_file: Optional[Path] = None,
        udi_provider: Callable[[], Any] = get_udi_manager,
        switch_stream: Callable[..., bool] = change_channel_stream,
        base_url_provider: Optional[Callable[[], Optional[str]]] = None,
        blank_probe: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        loop_probe: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        stream_checker_provider: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config_file = config_file
        self.safety_state_file = safety_state_file or (
            SAFETY_STATE_FILE
            if config_file == CONFIG_FILE
            else config_file.with_name(f"{config_file.stem}_safety_state.json")
        )
        self.udi_provider = udi_provider
        self.switch_stream = switch_stream
        self._uses_default_switch_stream = switch_stream is change_channel_stream
        self.base_url_provider = base_url_provider or (lambda: get_dispatcharr_config().get_base_url())
        self.blank_probe = blank_probe or self._run_blank_probe
        self.loop_probe = loop_probe or self._run_loop_probe
        self._uses_default_blank_probe = blank_probe is None
        self.stream_checker_provider = stream_checker_provider or self._default_stream_checker_provider
        self.clock = clock

        # Config mutations and the final stream-switch decision share one lock.
        # This gives exclusion updates a linear ordering against recovery calls:
        # once an exclusion PUT returns, no newly excluded channel can switch.
        self._config_mutation_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._lock = threading.RLock()
        self._config_revision = 0
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._external_watcher_api_key = read_external_secret(
            "SHADOW_WATCHER_API_KEY",
            "SHADOW_WATCHER_API_KEY_FILE",
        )
        self._watcher_api_key_managed_externally = bool(
            external_secret_source(
                "SHADOW_WATCHER_API_KEY",
                "SHADOW_WATCHER_API_KEY_FILE",
            )
        )
        self._config = self._load_config()
        self._events: deque[Dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self._watched: Dict[str, Dict[str, Any]] = {}
        self._last_excluded_active_targets: List[Dict[str, Any]] = []
        self._watcher_limit_skipped: List[Dict[str, Any]] = []
        self._watcher_absences: Dict[str, Dict[str, Any]] = {}
        self._viewer_absences: Dict[str, Dict[str, Any]] = {}
        self._viewer_left_finalized: Dict[str, Dict[str, Any]] = {}
        self._blank_counts: Dict[str, int] = defaultdict(int)
        self._detection_misses: Dict[str, int] = defaultdict(int)
        self._cooldowns: Dict[str, float] = {}
        self._switch_attempts: Dict[str, Dict[str, Any]] = {}
        self._switch_history: Dict[str, deque[float]] = defaultdict(deque)
        self._known_channel_ids_by_uuid: Dict[str, int] = {}
        self._known_channel_ids_by_stream_id: Dict[int, int] = {}
        self._pre_probe_metrics: Dict[str, int] = defaultdict(int)
        self._last_pre_probe: Optional[Dict[str, Any]] = None
        self._active_probes: set[str] = set()
        self._probe_cancel_events: Dict[str, threading.Event] = {}
        self._service_stop_probe_events: set[threading.Event] = set()
        self._persistent_watchers: Dict[str, Dict[str, Any]] = {}
        self._last_loop_probe_started_at: Dict[str, float] = {}
        self._last_scan_at: Optional[float] = None
        self._last_error: Optional[str] = None
        self._load_safety_state()

    def _load_config(self) -> Dict[str, Any]:
        payload = load_json_with_backup(
            self.config_file,
            default=None,
            validator=lambda value: isinstance(value, dict),
        )
        raw_payload = payload if payload is not None else {}
        raw_revision = raw_payload.get(CONFIG_REVISION_KEY)
        if (
            isinstance(raw_revision, int)
            and not isinstance(raw_revision, bool)
            and raw_revision >= 0
        ):
            self._config_revision = raw_revision
        config = normalize_config(raw_payload)
        if self._watcher_api_key_managed_externally:
            config["watcher_api_key"] = self._external_watcher_api_key or ""
        return config

    def _persist_config_candidate_locked(self, candidate: Dict[str, Any]) -> None:
        """Atomically persist and then publish a normalized config candidate."""
        persisted = dict(candidate)
        if self._watcher_api_key_managed_externally:
            persisted["watcher_api_key"] = ""
        next_revision = self._config_revision + 1
        persisted[CONFIG_REVISION_KEY] = next_revision
        try:
            atomic_write_json(self.config_file, persisted, sort_keys=True)
        except Exception:
            # atomic_write_json can raise after os.replace (for example while
            # fsyncing the directory or creating the first last-good copy).
            # Resolve that ambiguous commit before deciding whether memory may
            # advance; never leave durable revision N+1 behind memory at N.
            try:
                durable = json.loads(self.config_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                durable = None
            if durable != persisted:
                raise
        self._config = candidate
        self._config_revision = next_revision
        # A previous scan cannot explain capacity under a different configuration.
        self._watcher_limit_skipped = []

    def _save_config(self) -> None:
        """Persist the current config for compatibility with internal callers."""
        self._persist_config_candidate_locked(dict(self._config))

    def _load_safety_state(self) -> None:
        try:
            payload = load_json_with_backup(
                self.safety_state_file,
                default=None,
                validator=lambda value: isinstance(value, dict),
            )
            if payload is None:
                return
            if not isinstance(payload, dict):
                raise ValueError("safety state must be an object")

            now = self.clock()
            max_cooldown = int(
                self._config.get("channel_cooldown_seconds")
                or DEFAULT_CONFIG["channel_cooldown_seconds"]
            )
            cooldowns: Dict[str, float] = {}
            for channel_uuid, raw_until in (payload.get("cooldowns") or {}).items():
                try:
                    until = float(raw_until)
                except (TypeError, ValueError):
                    continue
                if until > now:
                    cooldowns[str(channel_uuid)] = min(until, now + max_cooldown)

            switch_history: Dict[str, deque[float]] = defaultdict(deque)
            for channel_uuid, raw_history in (payload.get("switch_history") or {}).items():
                if not isinstance(raw_history, list):
                    continue
                restored = []
                for raw_timestamp in raw_history:
                    try:
                        timestamp = min(float(raw_timestamp), now)
                    except (TypeError, ValueError):
                        continue
                    if 0 <= now - timestamp <= 3600:
                        restored.append(timestamp)
                if restored:
                    switch_history[str(channel_uuid)].extend(sorted(restored))

            with self._lock:
                self._cooldowns = cooldowns
                self._switch_history = switch_history
        except Exception as exc:
            logger.warning("Failed to load Shadow Monitor safety state: %s", exc)

    def _save_safety_state_locked(self) -> None:
        now = self.clock()
        cooldowns = {
            channel_uuid: until
            for channel_uuid, until in self._cooldowns.items()
            if until > now
        }
        switch_history = {
            channel_uuid: [timestamp for timestamp in history if 0 <= now - timestamp <= 3600]
            for channel_uuid, history in self._switch_history.items()
        }
        switch_history = {
            channel_uuid: history
            for channel_uuid, history in switch_history.items()
            if history
        }
        payload = {
            "version": SAFETY_STATE_VERSION,
            "updated_at": now,
            "cooldowns": cooldowns,
            "switch_history": switch_history,
        }
        try:
            atomic_write_json(self.safety_state_file, payload, sort_keys=True)
        except Exception as exc:
            logger.warning("Failed to persist Shadow Monitor safety state: %s", exc)

    def get_config(self, *, include_secret: bool = False) -> Dict[str, Any]:
        with self._lock:
            if include_secret:
                visible = dict(self._config)
                visible[CONFIG_REVISION_KEY] = self._config_revision
                return visible
            return self._public_config_locked()

    def _public_config_locked(self) -> Dict[str, Any]:
        visible = public_config(self._config)
        visible[CONFIG_REVISION_KEY] = self._config_revision
        visible["watcher_api_key_managed_externally"] = bool(
            self._watcher_api_key_managed_externally
        )
        return visible

    @staticmethod
    def _expected_config_revision(payload: Dict[str, Any]) -> Optional[int]:
        has_expected = "expected_config_revision" in payload
        has_roundtrip_revision = CONFIG_REVISION_KEY in payload
        expected = payload.pop("expected_config_revision", None)
        roundtrip_revision = payload.pop(CONFIG_REVISION_KEY, None)
        for present, value in (
            (has_expected, expected),
            (has_roundtrip_revision, roundtrip_revision),
        ):
            if present and (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise ShadowConfigValidationError()
        if has_expected and has_roundtrip_revision and expected != roundtrip_revision:
            raise ShadowConfigValidationError()
        if not has_expected:
            expected = roundtrip_revision if has_roundtrip_revision else None
        if expected is None and not (has_expected or has_roundtrip_revision):
            return None
        return expected

    def update_config(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(payload or {})
        expected_revision = self._expected_config_revision(payload)
        cancel_events: List[threading.Event] = []
        watcher_sessions: List[Dict[str, Any]] = []
        with self._config_mutation_lock:
            with self._lock:
                if (
                    expected_revision is not None
                    and expected_revision != self._config_revision
                ):
                    raise ShadowConfigConflictError(
                        expected_revision,
                        self._public_config_locked(),
                    )

                current = dict(self._config)
                if self._watcher_api_key_managed_externally:
                    payload.pop("clear_watcher_api_key", None)
                    payload.pop("watcher_api_key", None)
                    current["watcher_api_key"] = self._external_watcher_api_key or ""
                elif payload.get("clear_watcher_api_key"):
                    current["watcher_api_key"] = ""
                    payload.pop("watcher_api_key", None)
                elif payload.get("watcher_api_key", "") == "":
                    payload["watcher_api_key"] = current.get("watcher_api_key", "")

                candidate = normalize_config(payload, current)
                issue = _watcher_configuration_issue(candidate)
                next_last_error = self._last_error
                if issue and candidate["enabled"]:
                    candidate["enabled"] = False
                    next_last_error = issue["message"]
                elif not issue and next_last_error == WATCHER_API_KEY_REQUIRED_MESSAGE:
                    next_last_error = None

                # Publish no config or lifecycle side effect until persistence
                # succeeds. This keeps a failed write fully retryable.
                self._persist_config_candidate_locked(candidate)
                self._last_error = next_last_error
                cancel_events = list(self._probe_cancel_events.values())
                disallowed_cancel_events, watcher_sessions = (
                    self._detach_disallowed_targets_locked(candidate)
                )
                # The next scan rebuilds the selection. Don't report a count
                # above the new limit while old workers wind down.
                for key in list(self._watched)[candidate["max_concurrent_watchers"]:]:
                    self._watched.pop(key)
                    self._watcher_absences.pop(key, None)
                    self._viewer_absences.pop(key, None)
                cancel_events = list(dict.fromkeys(
                    cancel_events + disallowed_cancel_events
                ))
                # A persistent watcher embeds the full probe configuration in
                # its ffmpeg command (including the watcher credential and
                # user agent).  Retire every old-revision process before this
                # PUT returns; the next scan recreates eligible watchers from
                # the newly committed revision.
                watcher_sessions.extend(self._persistent_watchers.values())
                self._persistent_watchers = {}
                watcher_sessions = list({
                    id(session): session
                    for session in watcher_sessions
                }.values())
                enabled = candidate["enabled"]
                committed_revision = self._config_revision

            for cancel_event in cancel_events:
                cancel_event.set()
        for session in watcher_sessions:
            self._terminate_persistent_watcher_session(session)

        # Do not hold the mutation lock while stop() joins the worker. If a
        # newer writer won in between, that writer owns lifecycle reconciliation.
        if enabled:
            started = self.start(persist=False, expected_revision=committed_revision)
            if not started:
                # A previous worker may still be inside a blocking fetch after
                # stop() exhausted its bounded join.  Do not publish the
                # impossible enabled=true/running=false state as stable.
                with self._config_mutation_lock:
                    with self._lock:
                        if (
                            self._config_revision == committed_revision
                            and self._config.get("enabled")
                        ):
                            disabled = dict(self._config)
                            disabled["enabled"] = False
                            self._persist_config_candidate_locked(disabled)
        else:
            self.stop(persist=False, expected_revision=committed_revision)
        return self.get_config()

    def _target_allowed_by_config_locked(
        self,
        channel_uuid: str,
        target: Optional[Dict[str, Any]],
        config: Dict[str, Any],
    ) -> tuple[bool, Optional[str]]:
        target = target or {}
        channel_id = self._coerce_int(target.get("channel_id"))
        if channel_id is None:
            channel_id = self._known_channel_ids_by_uuid.get(channel_uuid)
        included_ids = {int(item) for item in config.get("included_channel_ids", [])}
        included_uuids = {str(item) for item in config.get("included_channel_uuids", [])}
        excluded_ids = {int(item) for item in config.get("excluded_channel_ids", [])}
        excluded_uuids = {str(item) for item in config.get("excluded_channel_uuids", [])}
        if channel_id in excluded_ids or channel_uuid in excluded_uuids:
            return False, "channel_excluded"
        if (
            (included_ids or included_uuids)
            and channel_id not in included_ids
            and channel_uuid not in included_uuids
        ):
            return False, "channel_not_included"
        return True, None

    def _config_snapshot_is_current_locked(self, config: Dict[str, Any]) -> bool:
        snapshot_revision = config.get(CONFIG_REVISION_KEY)
        if snapshot_revision is None:
            return True
        return (
            isinstance(snapshot_revision, int)
            and not isinstance(snapshot_revision, bool)
            and snapshot_revision == self._config_revision
        )

    def _detach_disallowed_targets_locked(
        self,
        config: Dict[str, Any],
    ) -> tuple[List[threading.Event], List[Dict[str, Any]]]:
        channel_uuids = (
            set(self._watched)
            | set(self._active_probes)
            | set(self._persistent_watchers)
            | set(self._probe_cancel_events)
        )
        cancel_events: List[threading.Event] = []
        watcher_sessions: List[Dict[str, Any]] = []
        excluded_by_uuid: Dict[str, Dict[str, Any]] = {}
        for target in self._last_excluded_active_targets:
            channel_uuid = str(target.get("channel_uuid") or "")
            if not channel_uuid:
                continue
            allowed, reason = self._target_allowed_by_config_locked(
                channel_uuid,
                target,
                config,
            )
            if allowed:
                continue
            retained_target = dict(target)
            retained_target["exclude_reason"] = reason
            excluded_by_uuid[channel_uuid] = retained_target
        for channel_uuid in channel_uuids:
            target = self._watched.get(channel_uuid)
            allowed, reason = self._target_allowed_by_config_locked(
                channel_uuid,
                target,
                config,
            )
            if allowed:
                continue
            cancel_event = self._probe_cancel_events.get(channel_uuid)
            if cancel_event is not None:
                cancel_events.append(cancel_event)
            detached_target = self._watched.pop(channel_uuid, None)
            if detached_target and int(detached_target.get("real_client_count") or 0) > 0:
                excluded_target = dict(detached_target)
                excluded_target["exclude_reason"] = reason
                excluded_by_uuid[channel_uuid] = excluded_target
            self._watcher_absences.pop(channel_uuid, None)
            self._viewer_absences.pop(channel_uuid, None)
            self._viewer_left_finalized.pop(channel_uuid, None)
            self._clear_detection_counts_locked(channel_uuid)
            self._switch_attempts.pop(channel_uuid, None)
            self._last_loop_probe_started_at.pop(channel_uuid, None)
            watcher_session = self._persistent_watchers.pop(channel_uuid, None)
            if watcher_session:
                watcher_sessions.append(watcher_session)
        self._last_excluded_active_targets = list(excluded_by_uuid.values())
        return cancel_events, watcher_sessions

    def learn_offline_image_from_current_frame(
        self,
        *,
        channel_ref: Optional[str] = None,
        enable_detection: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            targets = list(self._watched.values())
            if channel_ref:
                targets = [
                    target
                    for target in targets
                    if str(target.get("channel_ref")) == str(channel_ref)
                ]
            target = dict(targets[0]) if targets else {}
            config = dict(self._config)

        if not target:
            return {
                "success": False,
                "learned": False,
                "reason": "no_watched_channel",
                "message": "No active Shadow-watched channel is available.",
            }

        channel_uuid = target.get("channel_uuid")
        if not channel_uuid:
            return {
                "success": False,
                "learned": False,
                "reason": "missing_channel_uuid",
                "channel_ref": target.get("channel_ref"),
            }

        capture = self._capture_offline_image_hash(
            self._channel_proxy_url(str(channel_uuid), target.get("viewer_output_format")),
            config,
        )
        if not capture.get("success"):
            return {
                "success": False,
                "learned": False,
                "reason": capture.get("reason") or "frame_capture_failed",
                "channel_ref": target.get("channel_ref"),
                "stream_ref": target.get("stream_ref"),
            }

        phash = str(capture.get("offline_image_hash") or "").lower()
        if not OFFLINE_IMAGE_PHASH_RE.match(phash):
            return {
                "success": False,
                "learned": False,
                "reason": "invalid_captured_hash",
                "channel_ref": target.get("channel_ref"),
                "stream_ref": target.get("stream_ref"),
            }

        cancel_events: List[threading.Event] = []
        watcher_sessions: List[Dict[str, Any]] = []
        with self._config_mutation_lock:
            with self._lock:
                existing_hashes = _offline_image_hashes(
                    self._config.get("offline_image_reference_hashes")
                )
                valid_existing = _valid_offline_image_hashes(existing_hashes)
                threshold = int(self._config.get("offline_image_hash_threshold", 4))
                distances = [
                    distance
                    for distance in (
                        self._hash_distance(phash, candidate)
                        for candidate in valid_existing
                    )
                    if distance is not None
                ]
                nearest_distance = min(distances) if distances else None
                already_covered = nearest_distance is not None and nearest_distance <= threshold
                candidate = dict(self._config)
                changed = False
                if enable_detection and not candidate.get("offline_image_detection_enabled"):
                    candidate["offline_image_detection_enabled"] = True
                    changed = True
                if not already_covered:
                    candidate["offline_image_reference_hashes"] = existing_hashes + [phash]
                    changed = True
                if changed:
                    self._persist_config_candidate_locked(candidate)
                    cancel_events = list(self._probe_cancel_events.values())
                    watcher_sessions = list(self._persistent_watchers.values())
                    self._persistent_watchers = {}
                reference_count = len(
                    self._config.get("offline_image_reference_hashes") or []
                )
            for cancel_event in cancel_events:
                cancel_event.set()
        for session in watcher_sessions:
            self._terminate_persistent_watcher_session(session)

        details = {
            "reason": "offline_image",
            "offline_image_hash": phash,
            "offline_image_distance": nearest_distance,
            "reference_count": reference_count,
            "deduplicated": already_covered,
        }
        self._record_event("offline_image_learned", target, details)
        return {
            "success": True,
            "learned": not already_covered,
            "deduplicated": already_covered,
            "channel_ref": target.get("channel_ref"),
            "stream_ref": target.get("stream_ref"),
            "offline_image_hash": phash,
            "offline_image_distance": nearest_distance,
            "reference_count": reference_count,
            "config": self.get_config(),
            "status": self.get_status(),
        }

    def start(
        self,
        *,
        persist: bool = True,
        expected_revision: Optional[int] = None,
    ) -> bool:
        with self._lifecycle_lock:
            return self._start_with_lifecycle_lock(
                persist=persist,
                expected_revision=expected_revision,
            )

    def _start_with_lifecycle_lock(
        self,
        *,
        persist: bool,
        expected_revision: Optional[int],
    ) -> bool:
        with self._config_mutation_lock:
            with self._lock:
                if (
                    expected_revision is not None
                    and expected_revision != self._config_revision
                ):
                    return bool(self._thread and self._thread.is_alive())
                issue = _watcher_configuration_issue(self._config)
                if issue:
                    if persist:
                        candidate = dict(self._config)
                        candidate["enabled"] = False
                        self._persist_config_candidate_locked(candidate)
                    self._last_error = issue["message"]
                    return False
                if (
                    self._thread
                    and self._thread.is_alive()
                    and self._stop_event.is_set()
                ):
                    # stop() has a bounded join.  Never clear its stop signal
                    # underneath a worker that did not exit in time: doing so
                    # could make start() report success for a thread already
                    # committed to exiting.  A later explicit retry can start
                    # a fresh worker once this one is actually gone.
                    return False
                if (
                    self._thread
                    and self._thread.is_alive()
                    and self._config.get("enabled")
                ):
                    # An already-running start is an idempotent lifecycle
                    # request, not a config mutation.  Avoid advancing the
                    # revision underneath continuous probes that are already
                    # using the current snapshot.
                    return True
                if persist:
                    candidate = dict(self._config)
                    candidate["enabled"] = True
                    self._persist_config_candidate_locked(candidate)
                elif not self._config.get("enabled"):
                    return False
                if self._last_error == WATCHER_API_KEY_REQUIRED_MESSAGE:
                    self._last_error = None
                if self._thread and self._thread.is_alive():
                    return True
                self._stop_event.clear()
                start_revision = self._config_revision
                self._thread = None
                thread: Optional[threading.Thread] = None
                try:
                    thread = threading.Thread(
                        target=self._worker,
                        name="ShadowBlankMonitor",
                        daemon=True,
                    )
                    self._thread = thread
                    thread.start()
                except Exception:
                    self._stop_event.set()
                    if (
                        thread is not None
                        and self._thread is thread
                        and not thread.is_alive()
                    ):
                        self._thread = None
                    self._last_error = SHADOW_MONITOR_START_ERROR_MESSAGE
                    if (
                        self._config_revision == start_revision
                        and self._config.get("enabled")
                    ):
                        disabled = dict(self._config)
                        disabled["enabled"] = False
                        self._persist_config_candidate_locked(disabled)
                    logger.error(
                        "Shadow blank monitor worker thread failed to start",
                        exc_info=True,
                    )
                    raise
                return True

    def stop(
        self,
        *,
        persist: bool = True,
        expected_revision: Optional[int] = None,
    ) -> bool:
        with self._lifecycle_lock:
            return self._stop_with_lifecycle_lock(
                persist=persist,
                expected_revision=expected_revision,
            )

    def _stop_with_lifecycle_lock(
        self,
        *,
        persist: bool,
        expected_revision: Optional[int],
    ) -> bool:
        with self._config_mutation_lock:
            with self._lock:
                if (
                    expected_revision is not None
                    and expected_revision != self._config_revision
                ):
                    return not bool(self._thread and self._thread.is_alive())
                if persist:
                    candidate = dict(self._config)
                    candidate["enabled"] = False
                    self._persist_config_candidate_locked(candidate)
                self._stop_event.set()
                probe_cancel_events = list(self._probe_cancel_events.values())
                self._service_stop_probe_events.update(probe_cancel_events)
                self._watched = {}
                self._watcher_limit_skipped = []
                self._watcher_absences = {}
                self._viewer_absences = {}
                thread = self._thread
                stop_revision = self._config_revision
                watcher_sessions = list(self._persistent_watchers.values())
                self._persistent_watchers = {}
            for cancel_event in probe_cancel_events:
                cancel_event.set()
        if thread and thread.is_alive():
            thread.join(timeout=5)
        # A scan that was already inside a slow proxy-status fetch can finish
        # after the first clear. Clear the public snapshot again after the
        # worker had a chance to observe the stop event.
        with self._lock:
            if (
                self._config_revision == stop_revision
                and not self._config.get("enabled")
                and self._stop_event.is_set()
            ):
                self._watched = {}
                self._watcher_absences = {}
                self._viewer_absences = {}
        for session in watcher_sessions:
            self._terminate_persistent_watcher_session(session)
        return True

    def get_viewer_snapshot(self):
        """Read the client marker and dashboard context together, without diagnostics."""
        with self._lock:
            return self._config.get("watcher_user_agent") or "", {
                "enabled": bool(self._config.get("enabled")),
                "running": bool(self._thread and self._thread.is_alive()),
                "dry_run": bool(self._config.get("dry_run")),
                "watched_count": len(self._watched),
                "watched_channels": [self._public_target(t) for t in self._watched.values()],
                "last_event_type": self._events[0].get("type") if self._events else None,
            }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            now = self.clock()
            issue = _watcher_configuration_issue(self._config)
            watched_channels = [self._public_target(target) for target in self._watched.values()]
            excluded_active_channels = [
                self._public_excluded_target(target)
                for target in self._last_excluded_active_targets
            ]
            cooldowns = []
            for channel_uuid, until in self._cooldowns.items():
                if until <= now:
                    continue
                target = self._watched.get(channel_uuid, {"channel_ref": _ref("channel", channel_uuid)})
                cooldowns.append({
                    "channel_ref": target.get("channel_ref"),
                    "cooldown_seconds": max(0, int(until - now)),
                })
            recent_events = list(self._events)
            loop_gate_status = self._loop_detection_gate_status(self._config)
            return {
                "enabled": bool(self._config.get("enabled")),
                "running": bool(self._thread and self._thread.is_alive()),
                "dry_run": bool(self._config.get("dry_run")),
                "watch_mode": self._config.get("watch_mode"),
                "freeze_detection_enabled": bool(self._config.get("freeze_detection_enabled")),
                "garbled_audio_detection_enabled": bool(self._config.get("garbled_audio_detection_enabled")),
                "silent_audio_detection_enabled": bool(self._config.get("silent_audio_detection_enabled")),
                "offline_image_detection_enabled": bool(self._config.get("offline_image_detection_enabled")),
                "next_stream_pre_probe_enabled": bool(self._config.get("next_stream_pre_probe_enabled")),
                "demote_faulty_stream_on_switch": bool(self._config.get("demote_faulty_stream_on_switch")),
                "loop_detection_enabled": bool(self._config.get("loop_detection_enabled")),
                "loop_probe_duration_seconds": int(self._config.get("loop_probe_duration_seconds") or 0),
                "loop_switch_requires_pre_probe": LOOP_SWITCH_REQUIRES_PRE_PROBE,
                "loop_switch_gate_satisfied": bool(loop_gate_status.get("switch_gate_satisfied")),
                "loop_detection_gates": loop_gate_status,
                "configuration_required": bool(issue),
                "configuration_issue": issue["code"] if issue else None,
                "configuration_message": issue["message"] if issue else None,
                "has_watcher_api_key": bool(str(self._config.get("watcher_api_key") or "").strip()),
                "last_scan_at": self._last_scan_at,
                "last_error": self._last_error,
                "watched_count": len(watched_channels),
                "watched_channels": watched_channels,
                "max_concurrent_watchers": self._config["max_concurrent_watchers"],
                "watcher_limit_skipped_count": len(self._watcher_limit_skipped),
                "watcher_limit_skipped_channels": [dict(row) for row in self._watcher_limit_skipped],
                "excluded_active_count": len(excluded_active_channels),
                "excluded_active_channels": excluded_active_channels,
                "cooldowns": cooldowns,
                "recent_events": recent_events,
                "decision_history": recent_events,
                "switch_summary": self._switch_summary(recent_events, active_cooldowns=len(cooldowns)),
                "pre_probe": {
                    "metrics": dict(self._pre_probe_metrics),
                    "last": dict(self._last_pre_probe) if self._last_pre_probe else None,
                },
                "offline_image": _offline_image_config_status(self._config),
            }

    def _worker(self) -> None:
        logger.info("Shadow blank monitor started")
        while not self._stop_event.is_set():
            try:
                with self._lock:
                    enabled = bool(self._config.get("enabled"))
                    config = dict(self._config)
                    interval = self._next_scan_delay(config)
                if enabled:
                    self.run_once()
                self._stop_event.wait(interval)
            except Exception as exc:
                self._last_error = SHADOW_MONITOR_LOOP_ERROR_MESSAGE
                logger.error(f"Shadow blank monitor loop failed: {exc}", exc_info=True)
                self._stop_event.wait(30)
        logger.info("Shadow blank monitor stopped")

    @staticmethod
    def _next_scan_delay(config: Dict[str, Any]) -> int:
        if config.get("watch_mode") == "continuous":
            return int(config.get("watch_gap_seconds") or DEFAULT_CONFIG["watch_gap_seconds"])
        return int(config.get("poll_interval_seconds") or DEFAULT_CONFIG["poll_interval_seconds"])

    def run_once(
        self,
        *,
        force: bool = False,
        include_channel_ids: Any = None,
        include_channel_uuids: Any = None,
    ) -> Dict[str, Any]:
        with self._lock:
            config = dict(self._config)
            config[CONFIG_REVISION_KEY] = self._config_revision
        issue = _watcher_configuration_issue(config)
        if issue:
            with self._lock:
                self._last_error = issue["message"]
            return self.get_status()
        if not config.get("enabled") and not force:
            return self.get_status()

        restore_stop_event = False
        if force and self._stop_event.is_set():
            # Manual scans are allowed while the background monitor is disabled.
            # The worker stop event must not abort the one-off continuous probe.
            self._stop_event.clear()
            restore_stop_event = True

        self._last_scan_at = self.clock()
        try:
            udi = self.udi_provider()
            targets = self.discover_active_targets(
                udi,
                config,
                include_channel_ids=include_channel_ids,
                include_channel_uuids=include_channel_uuids,
                apply_watcher_limit=True,
                single_pass=force,
            )
            with self._lock:
                if not self._config_snapshot_is_current_locked(config):
                    return self.get_status()
            if not force and self._stop_event.is_set():
                with self._lock:
                    self._watched = {}
                    self._watcher_limit_skipped = []
                    self._last_excluded_active_targets = []
                    self._watcher_absences = {}
                    self._viewer_absences = {}
                return self.get_status()
            if not force:
                self._sync_persistent_watchers(targets, config)
            self._probe_targets(
                udi,
                targets,
                config,
                single_pass=force,
                allow_orphaned_watcher_reprobe=force and bool(include_channel_ids or include_channel_uuids),
            )
            self._last_error = None
        except Exception as exc:
            with self._lock:
                if self._config_snapshot_is_current_locked(config):
                    self._watcher_limit_skipped = []
                    self._last_error = SHADOW_MONITOR_SCAN_ERROR_MESSAGE
            logger.error(f"Shadow blank monitor scan failed: {exc}", exc_info=True)
        finally:
            if restore_stop_event:
                with self._lock:
                    if not self._config.get("enabled"):
                        self._stop_event.set()
        return self.get_status()

    @staticmethod
    def _post_switch_probe_duration_seconds(config: Dict[str, Any]) -> int:
        return max(
            3,
            min(12, ShadowBlankMonitorService._effective_pre_probe_duration_seconds(config)),
        )

    @staticmethod
    def _persistent_watcher_command(url: str, config: Dict[str, Any]) -> List[str]:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-user_agent",
            config.get("watcher_user_agent") or DEFAULT_CONFIG["watcher_user_agent"],
        ]
        headers = ShadowBlankMonitorService._watcher_probe_headers(config)
        if headers:
            command.extend(["-headers", headers])
        command.extend([
            "-i",
            url,
            "-map",
            "0:v:0?",
            "-map",
            "0:a:0?",
            "-c",
            "copy",
            "-f",
            "null",
            "-",
        ])
        return command

    def _channel_proxy_url(self, channel_uuid: str, output_format: Optional[str] = None) -> str:
        base_url = (self.base_url_provider() or "").rstrip("/")
        if not base_url:
            raise RuntimeError("Dispatcharr base URL is not configured")
        url = f"{base_url}/proxy/ts/stream/{channel_uuid}"
        # Never inherit a user/system HLS default without owning its session.
        canonical_format = self._normalize_proxy_output_format(output_format) or "mpegts"
        return f"{url}?output_format={canonical_format}"

    def _media_probe_url(self, _udi: Any, _target: Dict[str, Any], fallback_url: str) -> tuple[str, str]:
        """Probe the same Dispatcharr proxy path as the active viewer.

        Direct provider/source probes can look quieter in Dispatcharr because
        they do not appear as watcher clients, but they can still consume a
        second provider slot and trigger provider-side stream recovery. Shadow's
        low-impact mode should be visible and bounded, not hidden from the
        proxy path it is protecting.
        """
        return fallback_url, "channel_proxy"

    @staticmethod
    def _blank_probe_command(url: str, config: Dict[str, Any], *, continuous: bool = False) -> tuple[List[str], int]:
        duration = int(config["probe_duration_seconds"])
        headers = ""
        api_key = config.get("watcher_api_key")
        if api_key:
            headers = f"X-API-Key: {api_key}\r\nAuthorization: ApiKey {api_key}\r\n"

        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "info",
            "-user_agent",
            config.get("watcher_user_agent") or DEFAULT_CONFIG["watcher_user_agent"],
        ]
        if headers:
            command.extend(["-headers", headers])
        video_filters = [
            (
                f"blackdetect=d={float(config['blank_min_duration_seconds'])}:"
                f"pix_th={float(config['blank_pixel_threshold'])}"
            )
        ]
        if config.get("freeze_detection_enabled"):
            video_filters.append(
                f"freezedetect=n={float(config['freeze_noise_threshold'])}:"
                f"d={float(config['freeze_min_duration_seconds'])}"
            )
            video_filters.extend([
                "fps=1",
                "entropy",
                "metadata=mode=print",
            ])
        command.extend(["-i", url, "-vf", ",".join(video_filters)])
        if config.get("garbled_audio_detection_enabled") or config.get("silent_audio_detection_enabled"):
            audio_filters: List[str] = []
            if config.get("silent_audio_detection_enabled"):
                audio_filters.append(
                    "silencedetect="
                    f"n={int(config['silent_audio_noise_db'])}dB:"
                    f"d={float(config['silent_audio_min_duration_seconds'])}"
                )
            audio_filters.append("astats=metadata=1:reset=1")
            command.extend(["-af", ",".join(audio_filters)])
        else:
            command.append("-an")
        command.extend(["-f", "null", "-"])
        if not continuous:
            input_index = command.index("-vf")
            command[input_index:input_index] = ["-t", str(duration)]
        return command, duration

    @staticmethod
    def _probe_analysis_window_seconds(config: Dict[str, Any]) -> float:
        """Bound one shadow media analysis window to the enabled fault timers.

        Some Dispatcharr proxy formats only flush blackdetect/freezedetect
        segment summaries when ffmpeg exits. Keeping the downstream probe open
        forever makes a real black channel look healthy until the viewer leaves.
        This cap lets one confirmation window close quickly while preserving the
        configured per-fault minimum durations.
        """
        duration = float(config.get("probe_duration_seconds") or DEFAULT_CONFIG["probe_duration_seconds"])
        required_windows = [
            float(config.get("blank_min_duration_seconds", DEFAULT_CONFIG["blank_min_duration_seconds"])),
        ]
        if config.get("freeze_detection_enabled"):
            required_windows.append(float(
                config.get("freeze_min_duration_seconds", DEFAULT_CONFIG["freeze_min_duration_seconds"])
            ))
        if config.get("no_decodable_frames_detection_enabled", True):
            required_windows.append(float(
                config.get(
                    "no_decodable_frames_min_duration_seconds",
                    DEFAULT_CONFIG["no_decodable_frames_min_duration_seconds"],
                )
            ))
        if config.get("silent_audio_detection_enabled"):
            required_windows.append(float(
                config.get(
                    "silent_audio_min_duration_seconds",
                    DEFAULT_CONFIG["silent_audio_min_duration_seconds"],
                )
            ))
        # Add a small settle window so ffmpeg can flush final filter lines.
        analysis_window = max(required_windows or [duration]) + 2.0
        return max(1.0, min(duration, analysis_window))

    @staticmethod
    def _line_is_missing_audio(line: str) -> bool:
        lowered = (line or "").lower()
        return any(pattern in lowered for pattern in AUDIO_MISSING_PATTERNS) and (
            "audio" in lowered or ":a" in lowered
        )

    @staticmethod
    def _line_has_audio_stream(line: str) -> bool:
        return FFMPEG_STREAM_AUDIO_RE.search(line or "") is not None

    @staticmethod
    def _line_has_video_stream(line: str) -> bool:
        return FFMPEG_STREAM_VIDEO_RE.search(line or "") is not None

    @staticmethod
    def _line_marks_stream_mapping(line: str) -> bool:
        return FFMPEG_STREAM_MAPPING_RE.search(line or "") is not None

    @staticmethod
    def _output_has_video_without_audio(output: str) -> bool:
        saw_video_stream = False
        saw_audio_stream = False
        saw_stream_mapping = False
        saw_frame_progress = False
        saw_zero_audio_summary = False
        for line in (output or "").splitlines():
            if ShadowBlankMonitorService._line_has_audio_stream(line):
                saw_audio_stream = True
            if ShadowBlankMonitorService._line_has_video_stream(line):
                saw_video_stream = True
            if ShadowBlankMonitorService._line_marks_stream_mapping(line):
                saw_stream_mapping = True
            if FFMPEG_FRAME_RE.search(line):
                saw_frame_progress = True
            if FFMPEG_ZERO_AUDIO_SUMMARY_RE.search(line):
                saw_zero_audio_summary = True
        return saw_video_stream and not saw_audio_stream and (
            saw_stream_mapping or saw_frame_progress or saw_zero_audio_summary
        )

    @staticmethod
    def _line_is_garbled_audio(line: str) -> bool:
        lowered = (line or "").lower()
        if not lowered or ShadowBlankMonitorService._line_is_missing_audio(lowered):
            return False
        if any(pattern in lowered for pattern in AUDIO_ERROR_PATTERNS):
            return "audio" in lowered or ":a" in lowered or AUDIO_DECODER_RE.search(lowered) is not None
        if AUDIO_DECODER_RE.search(lowered) is None:
            return False
        return any(pattern in lowered for pattern in AUDIO_DECODER_ERROR_PATTERNS)

    @staticmethod
    def _parse_audio_detection(
        output: str,
        config: Dict[str, Any],
        *,
        observed_duration: float,
    ) -> Dict[str, Any]:
        result = {
            "garbled_audio_detected": False,
            "garbled_audio_error_count": 0,
            "garbled_audio_error": None,
            "silent_audio_detected": False,
            "silent_audio_duration_secs": None,
            "silent_audio_noise_db": None,
            "audio_stream_present": None,
        }
        if not (
            config.get("garbled_audio_detection_enabled")
            or config.get("silent_audio_detection_enabled")
        ):
            return result

        output = output or ""
        audio_missing = False
        garbled_count = 0
        first_garbled_line: Optional[str] = None
        active_silence_start: Optional[float] = None
        longest_silence = 0.0

        for line in output.splitlines():
            if ShadowBlankMonitorService._line_is_missing_audio(line):
                audio_missing = True
                continue
            if ShadowBlankMonitorService._line_is_garbled_audio(line):
                garbled_count += 1
                first_garbled_line = first_garbled_line or line.strip()[:160]

            silence_start = SILENCE_START_RE.search(line)
            if silence_start:
                try:
                    active_silence_start = max(0.0, float(silence_start.group("start")))
                except (TypeError, ValueError):
                    active_silence_start = None

            silence_duration = SILENCE_DURATION_RE.search(line)
            if silence_duration:
                try:
                    longest_silence = max(longest_silence, float(silence_duration.group("duration")))
                except (TypeError, ValueError):
                    pass
                active_silence_start = None
                continue

            silence_end = SILENCE_END_RE.search(line)
            if silence_end and active_silence_start is not None:
                try:
                    longest_silence = max(
                        longest_silence,
                        max(0.0, float(silence_end.group("end")) - active_silence_start),
                    )
                except (TypeError, ValueError):
                    pass
                active_silence_start = None

        if not audio_missing and ShadowBlankMonitorService._output_has_video_without_audio(output):
            audio_missing = True

        if active_silence_start is not None:
            longest_silence = max(longest_silence, max(0.0, float(observed_duration or 0.0) - active_silence_start))

        result["audio_stream_present"] = not audio_missing if (audio_missing or garbled_count or longest_silence) else None
        if audio_missing:
            if config.get("silent_audio_detection_enabled"):
                result["silent_audio_detected"] = True
                result["silent_audio_duration_secs"] = round(max(0.0, float(observed_duration or 0.0)), 3)
                result["silent_audio_noise_db"] = int(config.get("silent_audio_noise_db", DEFAULT_CONFIG["silent_audio_noise_db"]))
            return result

        if config.get("garbled_audio_detection_enabled"):
            threshold = int(config.get("garbled_audio_error_threshold", DEFAULT_CONFIG["garbled_audio_error_threshold"]))
            result["garbled_audio_error_count"] = garbled_count
            if garbled_count >= threshold:
                result["garbled_audio_detected"] = True
                result["garbled_audio_error"] = first_garbled_line or "audio_decode_errors"

        if config.get("silent_audio_detection_enabled"):
            min_duration = float(
                config.get(
                    "silent_audio_min_duration_seconds",
                    DEFAULT_CONFIG["silent_audio_min_duration_seconds"],
                )
            )
            result["silent_audio_duration_secs"] = round(longest_silence, 3) if longest_silence else None
            result["silent_audio_noise_db"] = int(config.get("silent_audio_noise_db", DEFAULT_CONFIG["silent_audio_noise_db"]))
            if longest_silence >= min_duration:
                result["silent_audio_detected"] = True

        return result

    @staticmethod
    def _parse_solid_color_detection(
        output: str,
        config: Dict[str, Any],
        *,
        observed_duration: float,
    ) -> Dict[str, Any]:
        result = {
            "solid_color_detected": False,
            "solid_color_duration_secs": None,
            "solid_color_normalized_entropy_max": None,
            "solid_color_sample_count": 0,
        }
        if not config.get("freeze_detection_enabled"):
            return result

        frame_values: Dict[int, Dict[str, float]] = {}
        current_frame: Optional[int] = None
        for line in (output or "").splitlines():
            frame_match = ENTROPY_FRAME_RE.search(line)
            if frame_match:
                try:
                    current_frame = int(frame_match.group("frame"))
                    frame_values.setdefault(current_frame, {})
                except (TypeError, ValueError):
                    current_frame = None
                continue

            value_match = ENTROPY_VALUE_RE.search(line)
            if not value_match or current_frame is None:
                continue
            try:
                value = float(value_match.group("value"))
            except (TypeError, ValueError):
                continue
            frame_values.setdefault(current_frame, {})[value_match.group("plane")] = value

        complete_frames = [
            values
            for values in frame_values.values()
            if all(plane in values for plane in ("Y", "U", "V"))
        ]
        if not complete_frames:
            return result

        frame_maxima = [max(values.values()) for values in complete_frames]
        low_entropy_samples = [
            value for value in frame_maxima if value <= SOLID_COLOR_ENTROPY_THRESHOLD
        ]
        result["solid_color_sample_count"] = len(low_entropy_samples)
        result["solid_color_normalized_entropy_max"] = round(max(frame_maxima), 4)

        min_duration = float(
            config.get("freeze_min_duration_seconds", DEFAULT_CONFIG["freeze_min_duration_seconds"])
        )
        low_entropy_ratio = len(low_entropy_samples) / max(1, len(complete_frames))
        if (
            len(low_entropy_samples) >= SOLID_COLOR_MIN_SAMPLES
            and low_entropy_ratio >= SOLID_COLOR_SAMPLE_RATIO_THRESHOLD
            and float(observed_duration or 0.0) >= min_duration
        ):
            result["solid_color_detected"] = True
            result["solid_color_duration_secs"] = round(float(observed_duration or 0.0), 3)
        return result

    @staticmethod
    def _offline_image_probe_command(url: str, config: Dict[str, Any]) -> List[str]:
        headers = ""
        api_key = config.get("watcher_api_key")
        if api_key:
            headers = f"X-API-Key: {api_key}\r\nAuthorization: ApiKey {api_key}\r\n"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-user_agent",
            config.get("watcher_user_agent") or DEFAULT_CONFIG["watcher_user_agent"],
        ]
        if headers:
            command.extend(["-headers", headers])
        offset = int(config.get("offline_image_capture_offset_seconds", 3))
        if offset > 0:
            command.extend(["-ss", str(offset)])
        command.extend(["-i", url, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"])
        return command

    @staticmethod
    def _hash_distance(left: str, right: str) -> Optional[int]:
        try:
            return bin(int(left, 16) ^ int(right, 16)).count("1")
        except (TypeError, ValueError):
            return None

    def _run_cancelable_command(
        self,
        command: List[str],
        config: Dict[str, Any],
        *,
        timeout: float,
        text: bool = False,
    ) -> subprocess.CompletedProcess:
        """Run a probe command with prompt per-channel cancellation when active."""
        cancel_event = config.get("_shadow_probe_cancel_event")
        provider_preempt_check = config.get("_shadow_provider_preempt_check")
        if cancel_event is None and not callable(provider_preempt_check):
            return subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                text=text,
            )

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
        )
        deadline = time.monotonic() + max(0.1, float(timeout))
        stdout: Any = "" if text else b""
        stderr: Any = "" if text else b""
        try:
            while True:
                if self._probe_cancelled(config):
                    if process.poll() is None:
                        process.terminate()
                    try:
                        stdout, stderr = process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        stdout, stderr = process.communicate(timeout=5)
                    return subprocess.CompletedProcess(
                        command,
                        process.returncode,
                        stdout,
                        stderr,
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    process.kill()
                    stdout, stderr = process.communicate(timeout=5)
                    raise subprocess.TimeoutExpired(
                        command,
                        timeout,
                        output=stdout,
                        stderr=stderr,
                    )
                try:
                    stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                    return subprocess.CompletedProcess(
                        command,
                        process.returncode,
                        stdout,
                        stderr,
                    )
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()

    @with_proxy_session
    def _capture_offline_image_hash(self, url: str, config: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from PIL import Image
            import imagehash
        except Exception as exc:
            return {
                "success": False,
                "reason": f"image_hash_unavailable:{type(exc).__name__}",
            }

        try:
            completed = self._run_cancelable_command(
                self._offline_image_probe_command(url, config),
                config,
                timeout=15,
            )
            if self._probe_cancelled(config):
                reason = (
                    "viewer_preempted"
                    if self._provider_viewer_preempted(config)
                    else "probe_cancelled"
                )
                return {"success": False, "reason": reason}
            if completed.returncode != 0 or not completed.stdout:
                return {
                    "success": False,
                    "reason": "frame_capture_failed",
                }

            image = Image.open(io.BytesIO(completed.stdout))
            return {
                "success": True,
                "offline_image_hash": str(imagehash.phash(image)).lower(),
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "reason": "frame_capture_timeout",
            }
        except Exception as exc:
            logger.debug("Shadow offline image hash capture failed: %s", exc)
            return {
                "success": False,
                "reason": type(exc).__name__,
            }

    def _run_offline_image_probe(self, url: str, config: Dict[str, Any]) -> Dict[str, Any]:
        result = {
            "offline_image_detected": False,
            "offline_image_hash": None,
            "offline_image_distance": None,
            "offline_image_reference_count": len(config.get("offline_image_reference_hashes") or []),
        }
        if not config.get("offline_image_detection_enabled"):
            return result
        invalid_hashes = _invalid_offline_image_hashes(config.get("offline_image_reference_hashes"))
        reference_hashes = _valid_offline_image_hashes(config.get("offline_image_reference_hashes"))
        result["offline_image_invalid_reference_count"] = len(invalid_hashes)
        if not reference_hashes:
            if invalid_hashes:
                result["offline_image_error"] = "no_valid_reference_hashes"
            return result

        capture = self._capture_offline_image_hash(url, config)
        if not capture.get("success"):
            result["offline_image_error"] = capture.get("reason")
            if capture.get("reason") == "viewer_preempted":
                result["stopped"] = True
                result["viewer_preempted"] = True
            return result

        phash = str(capture.get("offline_image_hash") or "").lower()
        result["offline_image_hash"] = phash
        distances = [
            distance
            for distance in (self._hash_distance(phash, candidate) for candidate in reference_hashes)
            if distance is not None
        ]
        if not distances:
            return result
        best_distance = min(distances)
        result["offline_image_distance"] = best_distance
        if best_distance <= int(config.get("offline_image_hash_threshold", 4)):
            result["offline_image_detected"] = True
        return result

    @staticmethod
    def _watcher_probe_headers(config: Dict[str, Any]) -> str:
        api_key = config.get("watcher_api_key")
        if not api_key:
            return ""
        return f"X-API-Key: {api_key}\r\nAuthorization: ApiKey {api_key}\r\n"

    @with_proxy_session
    def _run_loop_probe(self, url: str, config: Dict[str, Any]) -> Dict[str, Any]:
        stream_tag = _ref("shadow-loop-url", url)
        loop_detected, loop_duration, frames = _probe_stream_for_loops(
            url=url,
            stream_tag=stream_tag,
            probe_duration=int(config.get("loop_probe_duration_seconds", 120)),
            user_agent=config.get("watcher_user_agent") or DEFAULT_CONFIG["watcher_user_agent"],
            headers=self._watcher_probe_headers(config) or None,
            should_abort=config.get("_shadow_loop_abort_check"),
        )
        return {
            "loop_probe_ran": True,
            "loop_detected": bool(loop_detected),
            "loop_duration_secs": loop_duration,
            "loop_frames_processed": frames,
        }

    @staticmethod
    def _continuous_loop_probe_slice_seconds(config: Dict[str, Any]) -> float:
        """Keep continuous Shadow loop probes from blocking media-fault checks.

        Loop detection still gets enough wall time to satisfy the 10s sidecar
        loop threshold, but it must yield back to the watcher so black, freeze,
        silent-audio, and decode-fault checks can run again while a viewer is
        still active.
        """
        configured = float(
            config.get("loop_probe_duration_seconds")
            or DEFAULT_CONFIG["loop_probe_duration_seconds"]
        )
        analysis_window = ShadowBlankMonitorService._probe_analysis_window_seconds(config)
        return max(
            1.0,
            min(
                configured,
                max(CONTINUOUS_LOOP_PROBE_SLICE_MIN_SECONDS, analysis_window + 3.0),
            ),
        )

    def _run_loop_probe_if_enabled(
        self,
        url: str,
        target: Dict[str, Any],
        config: Dict[str, Any],
        *,
        udi: Any = None,
    ) -> Dict[str, Any]:
        if not config.get("loop_detection_enabled"):
            return {}
        loop_config = dict(config)
        channel_uuid = str(target.get("channel_uuid") or "")
        abort_state = {"viewer_left": False}
        loop_slice_seconds: Optional[float] = None
        loop_slice_deadline: Optional[float] = None
        if udi is not None and config.get("watch_mode") == "continuous":
            pending_loop_confirmation = (
                bool(channel_uuid)
                and self._current_detection_count(channel_uuid, "loop") > 0
            )
            interval_seconds = float(
                max(
                    self._continuous_loop_probe_slice_seconds(config),
                    float(config.get("loop_probe_duration_seconds") or DEFAULT_CONFIG["loop_probe_duration_seconds"]),
                )
            )
            now = self.clock()
            last_started = None
            if not pending_loop_confirmation:
                with self._lock:
                    last_started = self._last_loop_probe_started_at.get(channel_uuid)
            if last_started is not None:
                elapsed = now - float(last_started)
                if elapsed < interval_seconds:
                    return {
                        "loop_probe_ran": False,
                        "loop_detected": False,
                        "loop_probe_skipped": True,
                        "loop_probe_skip_reason": "loop_probe_interval",
                        "loop_probe_next_due_seconds": max(0, int(interval_seconds - elapsed)),
                    }
            if channel_uuid:
                with self._lock:
                    self._last_loop_probe_started_at[channel_uuid] = now
            loop_slice_seconds = self._continuous_loop_probe_slice_seconds(config)
            loop_slice_deadline = time.monotonic() + loop_slice_seconds

            def _abort_when_viewer_left() -> bool:
                try:
                    fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                    viewer_left = self._real_client_count(fresh_status, config, target) <= 0
                except Exception as exc:
                    logger.warning(f"Shadow loop probe viewer poll failed: {exc}")
                    viewer_left = False
                if viewer_left:
                    abort_state["viewer_left"] = True
                    return True
                if loop_slice_deadline is not None and time.monotonic() >= loop_slice_deadline:
                    abort_state["time_sliced"] = True
                    return True
                return False

            loop_config["_shadow_loop_abort_check"] = _abort_when_viewer_left
        prior_abort = loop_config.get("_shadow_loop_abort_check")

        def _abort_loop_probe() -> bool:
            return self._probe_cancelled(config) or bool(
                callable(prior_abort) and prior_abort()
            )

        loop_config["_shadow_loop_abort_check"] = _abort_loop_probe
        try:
            result = dict(self.loop_probe(url, loop_config) or {})
            result.setdefault("loop_probe_ran", True)
            result["loop_detected"] = bool(result.get("loop_detected"))
            if self._provider_viewer_preempted(config):
                result["loop_detected"] = False
                result["stopped"] = True
                result["viewer_preempted"] = True
            if abort_state.get("viewer_left"):
                result["viewer_left"] = True
            if abort_state.get("time_sliced") and not result.get("loop_detected"):
                result["loop_probe_sliced"] = True
                if loop_slice_seconds is not None:
                    result["loop_probe_slice_seconds"] = round(loop_slice_seconds, 3)
            return result
        except Exception as exc:
            logger.warning(
                "Shadow loop probe failed for %s: %s",
                target.get("channel_ref") or _ref("channel", target.get("channel_uuid")),
                exc,
            )
            return {
                "loop_probe_ran": False,
                "loop_detected": False,
                "loop_probe_error": type(exc).__name__,
            }

    @staticmethod
    def _parse_no_decodable_frames_detection(
        output: str,
        config: Dict[str, Any],
        *,
        observed_duration: float,
        returncode: Optional[int],
    ) -> Dict[str, Any]:
        result = {
            "no_decodable_frames_detected": False,
            "no_decodable_frames_duration_secs": None,
            "no_decodable_frames_error": None,
        }
        if not config.get("no_decodable_frames_detection_enabled", True):
            return result

        output = output or ""
        lowered = output.lower()
        decoded_frames = 0
        saw_media_stream = False
        saw_video_stream = False
        for line in output.splitlines():
            if ShadowBlankMonitorService._line_has_video_stream(line):
                saw_video_stream = True
                saw_media_stream = True
            if ShadowBlankMonitorService._line_has_audio_stream(line):
                saw_media_stream = True
            if ShadowBlankMonitorService._line_marks_stream_mapping(line):
                saw_media_stream = True
            match = FFMPEG_FRAME_RE.search(line)
            if match:
                try:
                    decoded_frames = max(decoded_frames, int(match.group("frames")))
                except (TypeError, ValueError):
                    continue

        matched_pattern = next(
            (pattern for pattern in NO_DECODABLE_FRAME_ERROR_PATTERNS if pattern in lowered),
            None,
        )
        if (
            not matched_pattern
            and saw_media_stream
            and not (decoded_frames > 0 and saw_video_stream)
        ):
            matched_pattern = "no decoded video frames"
        if not matched_pattern:
            return result
        if decoded_frames > 0:
            return result

        min_duration = float(
            config.get(
                "no_decodable_frames_min_duration_seconds",
                DEFAULT_CONFIG["no_decodable_frames_min_duration_seconds"],
            )
        )
        strong_terminal_error = (
            returncode not in (None, 0)
            and (
                "output file does not contain any stream" in lowered
                or "invalid data found" in lowered
                or (
                    "could not find codec parameters" in lowered
                    and "unspecified size" in lowered
                )
            )
        )
        if float(observed_duration or 0.0) < min_duration and not strong_terminal_error:
            return result

        result["no_decodable_frames_detected"] = True
        result["no_decodable_frames_duration_secs"] = round(
            max(float(observed_duration or 0.0), min_duration if strong_terminal_error else 0.0),
            3,
        )
        result["no_decodable_frames_error"] = matched_pattern
        return result

    @with_proxy_session
    def _run_blank_probe(self, url: str, config: Dict[str, Any]) -> Dict[str, Any]:
        command, duration = self._blank_probe_command(url, config)
        process_timeout = float(
            config.get("_shadow_probe_subprocess_timeout_seconds") or (duration + 15)
        )
        try:
            start = time.time()
            completed = self._run_cancelable_command(
                command,
                config,
                timeout=process_timeout,
                text=True,
            )
            if self._probe_cancelled(config):
                result = {"blank_detected": False, "stopped": True}
                if self._provider_viewer_preempted(config):
                    result["viewer_preempted"] = True
                return result
            elapsed = time.time() - start
            output = completed.stderr or ""
            parsed = _parse_blank_detection(
                output,
                duration,
                blank_ratio_threshold=float(config["blank_ratio_threshold"]),
            )
            if config.get("freeze_detection_enabled"):
                parsed.update(_parse_freeze_detection(
                    output,
                    duration,
                    freeze_ratio_threshold=float(config["freeze_ratio_threshold"]),
                ))
                parsed.update(self._parse_solid_color_detection(
                    output,
                    config,
                    observed_duration=duration,
                ))
            parsed.update(self._parse_audio_detection(
                output,
                config,
                observed_duration=elapsed,
            ))
            parsed.update(self._parse_no_decodable_frames_detection(
                output,
                config,
                observed_duration=elapsed,
                returncode=completed.returncode,
            ))
            offline_result = self._run_offline_image_probe(url, config)
            if offline_result.get("viewer_preempted"):
                return {
                    "blank_detected": False,
                    "stopped": True,
                    "viewer_preempted": True,
                }
            parsed.update(offline_result)
            decoded_frames, media_duration = self._probe_media_progress(output)
            media_window_complete = (
                decoded_frames > 0
                and media_duration + 1.0 >= float(duration)
            )
            parsed["returncode"] = completed.returncode
            parsed["probe_elapsed_seconds"] = round(max(0.0, elapsed), 3)
            parsed["probe_expected_duration_seconds"] = duration
            parsed["decoded_video_frames"] = decoded_frames
            parsed["probe_media_duration_seconds"] = round(media_duration, 3)
            parsed["probe_media_window_complete"] = media_window_complete
            parsed["probe_incomplete"] = not media_window_complete and elapsed + 1.0 < float(duration)
            return parsed
        except subprocess.TimeoutExpired as exc:
            if self._probe_cancelled(config):
                result = {"blank_detected": False, "stopped": True}
                if self._provider_viewer_preempted(config):
                    result["viewer_preempted"] = True
                return result
            raw_output = exc.stderr or ""
            if isinstance(raw_output, bytes):
                output = raw_output.decode("utf-8", errors="replace")
            else:
                output = str(raw_output)
            parsed = _parse_blank_detection(
                output,
                duration,
                blank_ratio_threshold=float(config["blank_ratio_threshold"]),
            )
            if config.get("freeze_detection_enabled"):
                parsed.update(_parse_freeze_detection(
                    output,
                    duration,
                    freeze_ratio_threshold=float(config["freeze_ratio_threshold"]),
                ))
                parsed.update(self._parse_solid_color_detection(
                    output,
                    config,
                    observed_duration=duration,
                ))
            parsed.update(self._parse_audio_detection(
                output,
                config,
                observed_duration=duration,
            ))
            parsed.update(self._parse_no_decodable_frames_detection(
                output,
                config,
                observed_duration=duration,
                returncode=None,
            ))
            offline_result = self._run_offline_image_probe(url, config)
            if offline_result.get("viewer_preempted"):
                return {
                    "blank_detected": False,
                    "stopped": True,
                    "viewer_preempted": True,
                }
            parsed.update(offline_result)
            decoded_frames, media_duration = self._probe_media_progress(output)
            media_window_complete = (
                decoded_frames > 0
                and media_duration + 1.0 >= float(duration)
            )
            parsed["decoded_video_frames"] = decoded_frames
            parsed["probe_media_duration_seconds"] = round(media_duration, 3)
            parsed["probe_media_window_complete"] = media_window_complete
            parsed["probe_teardown_timeout"] = True
            if not media_window_complete:
                parsed["timeout"] = True
            parsed["probe_elapsed_seconds"] = duration
            parsed["probe_expected_duration_seconds"] = duration
            parsed["probe_incomplete"] = False
            return parsed

    @staticmethod
    def _probe_media_progress(output: str) -> tuple[int, float]:
        decoded_frames = 0
        media_duration = 0.0
        for line in (output or "").splitlines():
            progress_time = _parse_ffmpeg_progress_time(line)
            if progress_time is not None:
                media_duration = max(media_duration, progress_time)
        for match in FFMPEG_FRAME_RE.finditer(output or ""):
            try:
                decoded_frames = max(decoded_frames, int(match.group("frames")))
            except (TypeError, ValueError):
                continue
        return decoded_frames, media_duration

    @staticmethod
    def _detection_thresholds(config: Dict[str, Any]) -> Dict[str, Any]:
        return {
            key: config.get(key)
            for keys in DETECTION_THRESHOLD_KEYS.values()
            for key in keys
            if key in config
        }

    @staticmethod
    def _event_trigger_reason(event_type: str, details: Dict[str, Any]) -> Optional[str]:
        explicit = (
            details.get("trigger_reason")
            or details.get("reason")
            or PENDING_EVENT_REASONS.get(event_type)
        )
        if explicit:
            return str(explicit)
        if event_type == "probe_ok":
            return "probe_ok"
        if event_type in PRE_PROBE_EVENT_TYPES:
            return "pre_probe"
        if event_type in GUARD_EVENT_TYPES:
            return event_type
        return None

    @staticmethod
    def _event_decision_group(event_type: str) -> str:
        if event_type in SWITCH_EVENT_TYPES:
            return "switch"
        if event_type in PRE_PROBE_EVENT_TYPES:
            return "pre_probe"
        if event_type in GUARD_EVENT_TYPES:
            return "guard"
        if event_type.endswith("_pending") or event_type == "probe_ok":
            return "probe"
        if event_type == "offline_image_learned":
            return "learn"
        if event_type in {"viewer_left", "watcher_reconnecting", "watcher_recovered", "watcher_orphaned"}:
            return "watcher"
        if event_type == "no_alternative":
            return "skip"
        return "other"

    @staticmethod
    def _switch_summary(events: Iterable[Dict[str, Any]], *, active_cooldowns: int = 0) -> Dict[str, Any]:
        summary: Dict[str, Any] = {
            "window_events": 0,
            "successful_switches": 0,
            "failed_switches": 0,
            "dry_run_switches": 0,
            "api_completed_switches": 0,
            "api_successful_switch_calls": 0,
            "pending_post_switch_verifications": 0,
            "external_stream_changes": 0,
            "skipped_switches": 0,
            "pre_probe_prevented_switches": 0,
            "loop_pre_probe_required_skips": 0,
            "recovery_guard_prevented_switches": 0,
            "stale_stream_guard_skips": 0,
            "cooldown_skips": 0,
            "rate_limited_skips": 0,
            "quality_guard_skips": 0,
            "active_cooldowns": int(active_cooldowns),
            "prevented_false_switches": 0,
            "last_switch_reason": None,
            "last_switch_at": None,
            "last_switch_result": None,
        }
        event_list = list(events or [])
        finalized_switch_attempts = {
            str(details.get("switch_attempt_ref"))
            for event in event_list
            if isinstance(event, dict)
            and event.get("type") in {"switch_success", "switch_failed"}
            and isinstance((details := event.get("details")), dict)
            and details.get("switch_attempt_ref")
        }
        for event in event_list:
            if not isinstance(event, dict):
                continue
            summary["window_events"] += 1
            event_type = event.get("type")
            details = event.get("details") if isinstance(event.get("details"), dict) else {}
            reason = (
                details.get("trigger_reason")
                or event.get("trigger_reason")
                or details.get("reason")
            )

            if event_type == "switch_success":
                summary["successful_switches"] += 1
            elif event_type == "switch_failed":
                summary["failed_switches"] += 1
            elif event_type == "dry_run_switch":
                summary["dry_run_switches"] += 1
            elif event_type == "switch_api_completed":
                summary["api_completed_switches"] += 1
                if details.get("switch_api_success"):
                    summary["api_successful_switch_calls"] += 1
                switch_attempt_ref = details.get("switch_attempt_ref")
                if (
                    details.get("post_switch_verification_pending")
                    and (
                        not switch_attempt_ref
                        or str(switch_attempt_ref) not in finalized_switch_attempts
                    )
                ):
                    summary["pending_post_switch_verifications"] += 1
            elif event_type == "external_stream_change":
                summary["external_stream_changes"] = int(summary.get("external_stream_changes", 0)) + 1
            elif event_type == "no_alternative":
                summary["skipped_switches"] += 1
                if isinstance(details.get("pre_probe"), dict):
                    summary["pre_probe_prevented_switches"] += 1
            elif event_type == "watcher_recovery_guard":
                summary["skipped_switches"] += 1
                summary["recovery_guard_prevented_switches"] += 1
            elif event_type == "loop_pre_probe_required":
                summary["skipped_switches"] += 1
                summary["loop_pre_probe_required_skips"] += 1
            elif event_type == "stale_stream_guard":
                summary["skipped_switches"] += 1
                summary["stale_stream_guard_skips"] += 1
            elif event_type == "cooldown":
                summary["cooldown_skips"] += 1
            elif event_type == "switch_rate_limited":
                summary["skipped_switches"] += 1
                summary["rate_limited_skips"] += 1
            elif event_type == "quality_check_active":
                summary["quality_guard_skips"] += 1

            if event_type in SWITCH_EVENT_TYPES and summary["last_switch_result"] is None:
                summary["last_switch_result"] = event_type
                summary["last_switch_reason"] = reason
                summary["last_switch_at"] = event.get("timestamp")

        summary["prevented_false_switches"] = (
            summary["pre_probe_prevented_switches"]
            + summary["loop_pre_probe_required_skips"]
            + summary["recovery_guard_prevented_switches"]
            + summary["stale_stream_guard_skips"]
            + summary["rate_limited_skips"]
        )
        return summary

    @staticmethod
    def _compact_probe_context(
        reason: Optional[str],
        probe: Optional[Dict[str, Any]],
        thresholds: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not reason or reason not in DETECTION_REASONS or not isinstance(probe, dict):
            return None

        measurements = {
            key: probe.get(key)
            for key in DETECTION_MEASUREMENT_KEYS.get(reason, ())
            if probe.get(key) is not None
        }
        threshold_values = {
            key: (thresholds or {}).get(key)
            for key in DETECTION_THRESHOLD_KEYS.get(reason, ())
            if (thresholds or {}).get(key) is not None
        }
        if not measurements and not threshold_values:
            return {"reason": reason}
        context: Dict[str, Any] = {"reason": reason}
        if measurements:
            context["measurements"] = measurements
        if threshold_values:
            context["thresholds"] = threshold_values
        return context

    @staticmethod
    def _viewer_context(target: Dict[str, Any]) -> Dict[str, Any]:
        allowed = (
            "real_client_count",
            "watcher_client_count",
            "watcher_state",
            "watcher_client_ref",
            "watcher_uptime_seconds",
            "watcher_absent_seconds",
            "watcher_recovered_after_seconds",
            "persistent_watcher_state",
            "persistent_watcher_uptime_seconds",
        )
        return {
            key: target.get(key)
            for key in allowed
            if target.get(key) is not None
        }

    def _event_details_with_context(
        self,
        event_type: str,
        target: Dict[str, Any],
        details: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        enriched = dict(details or {})
        reason = self._event_trigger_reason(event_type, enriched)
        if reason:
            enriched.setdefault("trigger_reason", reason)
        if target.get("stream_ref"):
            enriched.setdefault("origin_stream_ref", target.get("stream_ref"))

        viewer_context = self._viewer_context(target)
        if viewer_context:
            enriched.setdefault("viewer_context", viewer_context)

        detection_context = self._compact_probe_context(
            reason,
            target.get("last_probe"),
            target.get("last_probe_thresholds"),
        )
        if detection_context:
            if "confirmations" in enriched:
                detection_context["confirmations"] = enriched.get("confirmations")
            if "required" in enriched:
                detection_context["required"] = enriched.get("required")
            enriched.setdefault("detection", detection_context)

        if event_type in SWITCH_EVENT_TYPES:
            enriched.setdefault("switch_result", event_type)
        return enriched

    def _record_event(self, event_type: str, target: Dict[str, Any], details: Dict[str, Any]) -> None:
        details = self._event_details_with_context(event_type, target, details)
        event = {
            "timestamp": self.clock(),
            "type": event_type,
            "decision_group": self._event_decision_group(event_type),
            "trigger_reason": details.get("trigger_reason"),
            "channel_ref": target.get("channel_ref"),
            "stream_ref": target.get("stream_ref"),
            "real_client_count": target.get("real_client_count"),
            "details": details,
        }
        with self._lock:
            channel_uuid = str(target.get("channel_uuid") or "")
            if channel_uuid:
                allowed, _reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    target,
                    self._config,
                )
                if not allowed:
                    return
            if event_type in {"switch_success", "switch_failed"}:
                switch_attempt_ref = details.get("switch_attempt_ref")
                if switch_attempt_ref:
                    # The API-completed event is deliberately provisional so
                    # cancellation after the external side effect remains
                    # visible.  Once verification reaches a final result,
                    # replace that provisional row instead of showing one
                    # logical switch twice in Decision History.
                    self._events = deque(
                        (
                            existing
                            for existing in self._events
                            if not (
                                existing.get("type") == "switch_api_completed"
                                and isinstance(existing.get("details"), dict)
                                and existing["details"].get("switch_attempt_ref")
                                == switch_attempt_ref
                            )
                        ),
                        maxlen=MAX_EVENTS,
                    )
            self._events.appendleft(event)
            watched = self._watched.get(target.get("channel_uuid"))
            if watched is not None:
                watched["last_event"] = event
                if target.get("last_probe"):
                    watched["last_probe"] = target["last_probe"]
        logger.info(
            f"Shadow blank monitor event={event_type} "
            f"channel_ref={event['channel_ref']} stream_ref={event['stream_ref']}"
        )
        if event_type == "viewer_left" and target.get("channel_uuid"):
            channel_uuid = str(target.get("channel_uuid"))
            self._cancel_active_probe(channel_uuid)
            self._stop_persistent_watcher(channel_uuid)
            with self._lock:
                self._last_loop_probe_started_at.pop(channel_uuid, None)
                self._viewer_absences.pop(channel_uuid, None)

    @staticmethod
    def _default_stream_checker_provider() -> Any:
        from apps.stream.stream_checker_service import get_stream_checker_service

        return get_stream_checker_service()

    def _quality_checker_conflicts(self, target: Dict[str, Any], config: Dict[str, Any]) -> bool:
        if not config.get("skip_during_quality_check", False):
            return False

        channel_id = target.get("channel_id")
        if channel_id is None:
            return False

        try:
            checker = self.stream_checker_provider()
            status = checker.get_status() if checker else {}
        except Exception as exc:
            logger.warning(f"Shadow blank monitor could not read quality checker status: {exc}")
            return True

        queue_status = status.get("queue") or {}
        progress = status.get("progress") or {}
        current_channel = queue_status.get("current_channel") or progress.get("channel_id")

        try:
            if current_channel is not None and int(current_channel) == int(channel_id):
                return True
        except (TypeError, ValueError):
            pass

        if status.get("stream_checking_mode") and queue_status.get("in_progress", 0) and current_channel is None:
            return True

        return False

    @staticmethod
    def _parse_program_time(value: Any) -> Optional[datetime]:
        if not value:
            return None
        if isinstance(value, datetime):
            parsed = value
        else:
            text = str(value).strip()
            if not text:
                return None
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _normalize_program_payload(cls, program: Dict[str, Any], *, state: str) -> Optional[Dict[str, Any]]:
        title = (
            program.get("title")
            or program.get("program_title")
            or program.get("name")
        )
        if not title:
            return None
        start = program.get("start_time") or program.get("start") or program.get("starts_at")
        end = program.get("end_time") or program.get("end") or program.get("ends_at")
        payload = {
            "title": str(title),
            "state": state,
        }
        if start:
            payload["start_time"] = str(start)
        if end:
            payload["end_time"] = str(end)
        return payload

    def _current_epg_program(
        self,
        channel: Optional[Dict[str, Any]],
        raw_status: Dict[str, Any],
        numeric_channel_id: Optional[int],
    ) -> Optional[Dict[str, Any]]:
        for key in ("current_program", "epg_program", "program"):
            program = raw_status.get(key)
            if isinstance(program, dict):
                normalized = self._normalize_program_payload(program, state="current")
                if normalized:
                    return normalized

        status_title = (
            raw_status.get("program_title")
            or raw_status.get("epg_title")
            or raw_status.get("current_program_title")
        )
        if status_title:
            return {"title": str(status_title), "state": "current"}

        tvg_id = (channel or {}).get("tvg_id") or raw_status.get("tvg_id")
        if numeric_channel_id is None and not tvg_id:
            return None

        try:
            from apps.automation.scheduling_service import get_scheduling_service

            service = get_scheduling_service()
            programs = service.get_programs_by_channel(numeric_channel_id, tvg_id=tvg_id)
        except Exception as exc:
            logger.debug("Shadow monitor could not read EPG program: %s", exc)
            return None

        if not isinstance(programs, list) or not programs:
            return None

        now = datetime.now(timezone.utc)
        upcoming: List[tuple[datetime, Dict[str, Any]]] = []
        for program in programs:
            if not isinstance(program, dict):
                continue
            start = self._parse_program_time(program.get("start_time") or program.get("start"))
            end = self._parse_program_time(program.get("end_time") or program.get("end"))
            if start and end and start <= now <= end:
                return self._normalize_program_payload(program, state="current")
            if start and start > now:
                upcoming.append((start, program))

        if upcoming:
            upcoming.sort(key=lambda item: item[0])
            return self._normalize_program_payload(upcoming[0][1], state="upcoming")
        return None

    @staticmethod
    def _public_target(target: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "channel_ref",
            "channel_id",
            "stream_ref",
            "real_client_count",
            "watcher_client_count",
            "watcher_client_ref",
            "watcher_connected_at",
            "watcher_uptime_seconds",
            "watcher_state",
            "watcher_absent_since",
            "watcher_absent_seconds",
            "watcher_recovered_after_seconds",
            "last_watcher_client_ref",
            "viewer_state",
            "viewer_left_grace_active",
            "viewer_absent_since",
            "viewer_absent_seconds",
            "viewer_left_grace_seconds",
            "viewer_left_grace_remaining_seconds",
            "skip_probe_reason",
            "persistent_watcher_state",
            "persistent_watcher_started_at",
            "persistent_watcher_uptime_seconds",
            "persistent_watcher_pid",
            "state",
            "current_program",
            "channel_name",
            "cooldown_seconds",
            "viewer_output_format",
            "probe_state",
            "probe_active",
            "active_probe_started_at",
            "next_probe_at",
            "last_probe",
            "last_event",
        }
        return {key: value for key, value in target.items() if key in allowed}

    @staticmethod
    def _public_excluded_target(target: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "channel_ref",
            "channel_id",
            "channel_name",
            "stream_ref",
            "real_client_count",
            "watcher_client_count",
            "state",
            "current_program",
            "viewer_output_format",
            "exclude_reason",
        }
        return {key: value for key, value in target.items() if key in allowed}


_shadow_monitor_instance: Optional[ShadowBlankMonitorService] = None
_shadow_monitor_lock = threading.Lock()


def get_shadow_blank_monitor_service() -> ShadowBlankMonitorService:
    global _shadow_monitor_instance
    with _shadow_monitor_lock:
        if _shadow_monitor_instance is None:
            _shadow_monitor_instance = ShadowBlankMonitorService()
        return _shadow_monitor_instance
