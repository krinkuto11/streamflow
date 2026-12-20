"""Track fault confirmations and the watcher recovery guard."""

from __future__ import annotations

from typing import Any, Dict, Optional

from apps.stream.shadow.common import (
    LOOP_PENDING_PROBE_OK_MISS_TOLERANCE,
    MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS,
    VIDEO_FAULT_CONFIRMATION_KEY,
    VIDEO_FAULT_CONFIRMATION_REASONS,
    _ref,
)


class ShadowConfirmationMixin:
    @staticmethod
    def _detection_count_key(channel_uuid: str, reason: str) -> str:
        return f"{channel_uuid}:{reason or 'blank'}"

    @staticmethod
    def _confirmation_count_reason(reason: str) -> str:
        if reason in VIDEO_FAULT_CONFIRMATION_REASONS:
            return VIDEO_FAULT_CONFIRMATION_KEY
        return reason or "blank"

    def _clear_detection_counts_locked(self, channel_uuid: str) -> None:
        self._blank_counts.pop(channel_uuid, None)
        self._blank_counts.pop(
            self._detection_count_key(channel_uuid, VIDEO_FAULT_CONFIRMATION_KEY),
            None,
        )
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "blank"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "freeze"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "solid_color"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "no_decodable_frames"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "garbled_audio"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "silent_audio"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "offline_image"), None)
        self._blank_counts.pop(self._detection_count_key(channel_uuid, "loop"), None)
        self._detection_misses.pop(channel_uuid, None)
        self._detection_misses.pop(
            self._detection_count_key(channel_uuid, VIDEO_FAULT_CONFIRMATION_KEY),
            None,
        )
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "blank"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "freeze"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "solid_color"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "no_decodable_frames"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "garbled_audio"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "silent_audio"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "offline_image"), None)
        self._detection_misses.pop(self._detection_count_key(channel_uuid, "loop"), None)

    def _reset_blank_count(self, channel_uuid: str) -> None:
        with self._lock:
            self._clear_detection_counts_locked(channel_uuid)

    def _reset_blank_count_after_probe_ok(
        self,
        channel_uuid: str,
        config: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        loop_key = self._detection_count_key(channel_uuid, "loop")
        with self._lock:
            loop_count = int(self._blank_counts.get(loop_key) or 0)
            loop_misses = int(self._detection_misses.get(loop_key) or 0)
            preserve_loop = (
                bool(config.get("loop_detection_enabled"))
                and loop_count > 0
                and loop_misses < LOOP_PENDING_PROBE_OK_MISS_TOLERANCE
            )
            self._clear_detection_counts_locked(channel_uuid)
            if not preserve_loop:
                return None
            self._blank_counts[loop_key] = loop_count
            self._detection_misses[loop_key] = loop_misses + 1
            return {
                "reason": "loop",
                "confirmations": loop_count,
                "misses": loop_misses + 1,
                "miss_tolerance": LOOP_PENDING_PROBE_OK_MISS_TOLERANCE,
            }

    def _reset_detection_state(self, channel_uuid: str) -> None:
        self._reset_blank_count(channel_uuid)
        self._clear_switch_attempts(channel_uuid)

    def _increment_blank_count(self, channel_uuid: str, reason: str = "blank") -> int:
        count_reason = self._confirmation_count_reason(reason)
        key = self._detection_count_key(channel_uuid, count_reason)
        with self._lock:
            if count_reason == VIDEO_FAULT_CONFIRMATION_KEY and not self._blank_counts.get(key):
                self._blank_counts[key] = max(
                    int(
                        self._blank_counts.get(self._detection_count_key(channel_uuid, "blank"))
                        or 0
                    ),
                    int(
                        self._blank_counts.get(self._detection_count_key(channel_uuid, "freeze"))
                        or 0
                    ),
                )
            self._blank_counts[key] += 1
            self._detection_misses[key] = 0
            return self._blank_counts[key]

    def _current_detection_count(self, channel_uuid: str, reason: str = "blank") -> int:
        count_reason = self._confirmation_count_reason(reason)
        key = self._detection_count_key(channel_uuid, count_reason)
        with self._lock:
            current_count = int(self._blank_counts.get(key) or 0)
            if current_count or count_reason != VIDEO_FAULT_CONFIRMATION_KEY:
                return current_count
            return max(
                int(
                    self._blank_counts.get(self._detection_count_key(channel_uuid, "blank"))
                    or 0
                ),
                int(
                    self._blank_counts.get(self._detection_count_key(channel_uuid, "freeze"))
                    or 0
                ),
            )

    @staticmethod
    def _required_confirmations(
        config: Dict[str, Any],
        reason: str,
        guard_details: Optional[Dict[str, Any]] = None,
        *,
        target: Optional[Dict[str, Any]] = None,
    ) -> int:
        confirmations = int(config.get("confirmation_count", 2))
        if (
            reason == "freeze"
            and isinstance(target, dict)
            and (target.get("last_probe") or {}).get("audio_stream_present") is True
        ):
            confirmations = max(confirmations, 2)
        if guard_details is not None and reason in MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS:
            return max(confirmations, 2)
        return confirmations

    def _watcher_recovery_guard_details(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        fresh_status: Dict[str, Any],
        config: Dict[str, Any],
        *,
        reason: str,
    ) -> Optional[Dict[str, Any]]:
        if config.get("watch_mode") != "continuous":
            return None

        with self._lock:
            watched = dict(self._watched.get(channel_uuid) or {})
        recovery_age = watched.get("watcher_recovered_after_seconds")
        guard_details: Optional[Dict[str, Any]] = None
        if recovery_age is not None:
            if self._watcher_recovery_matches_current_probe_window(
                target,
                watched,
                config,
                reason=reason,
                recovery_age=recovery_age,
            ):
                return None
            guard_details = {
                "reason": reason,
                "watcher_recovered_after_seconds": recovery_age,
            }
        else:
            fresh_details = self._watcher_client_details(fresh_status, config)
            if (
                self._watcher_client_started_with_current_probe(target, fresh_details)
                or self._watcher_status_has_current_probe_client(target, fresh_status, config)
            ):
                return None
            target_watcher_ref = target.get("watcher_client_ref")
            fresh_watcher_ref = fresh_details.get("watcher_client_ref")
            if target_watcher_ref and fresh_watcher_ref and fresh_watcher_ref != target_watcher_ref:
                guard_details = {
                    "reason": reason,
                    "last_watcher_client_ref": target_watcher_ref,
                    "watcher_client_ref": fresh_watcher_ref,
                }
            elif not target_watcher_ref and fresh_watcher_ref:
                guard_details = {
                    "reason": reason,
                    "watcher_client_ref": fresh_watcher_ref,
                    "watcher_client_count": fresh_details.get("watcher_client_count"),
                }

        return guard_details

    @staticmethod
    def _watcher_client_started_with_current_probe(
        target: Dict[str, Any],
        watcher_details: Dict[str, Any],
    ) -> bool:
        try:
            probe_started = float(target.get("active_probe_started_at"))
            watcher_connected = float(watcher_details.get("watcher_connected_at"))
        except (TypeError, ValueError):
            return False
        return watcher_connected >= probe_started - 0.5

    def _watcher_status_has_current_probe_client(
        self,
        target: Dict[str, Any],
        status: Dict[str, Any],
        config: Dict[str, Any],
    ) -> bool:
        try:
            probe_started = float(target.get("active_probe_started_at"))
        except (TypeError, ValueError):
            return False

        marker = self._watcher_client_marker(config)
        if not marker:
            return False
        clients = status.get("clients")
        if isinstance(clients, dict):
            clients = list(clients.values())
        if not isinstance(clients, list):
            return False

        for client in clients:
            if marker not in self._client_text(client).lower():
                continue
            connected_at = None
            if isinstance(client, dict):
                connected_at = client.get("connected_at") or client.get("started_at")
            try:
                watcher_connected = float(connected_at)
            except (TypeError, ValueError):
                continue
            if watcher_connected >= probe_started - 0.5:
                return True
        return False

    def _is_low_impact_probe_client_settling(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        status: Dict[str, Any],
        config: Dict[str, Any],
        watcher_count: Any = None,
    ) -> bool:
        if config.get("watch_mode") != "continuous":
            return False
        if not self._uses_default_blank_probe:
            return False
        if self._persistent_watcher_configured(config):
            return False
        if self._has_pending_detection(channel_uuid):
            return False
        try:
            count_source = watcher_count if watcher_count is not None else target.get("watcher_client_count")
            count = int(count_source or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            return False
        return self._watcher_status_has_current_probe_client(target, status, config)

    @staticmethod
    def _mark_shadow_probe_client_settling(target: Dict[str, Any], watcher_count: Any = None) -> None:
        try:
            raw_count = int(watcher_count or 0)
        except (TypeError, ValueError):
            raw_count = 0
        for key in (
            "watcher_client_ref",
            "watcher_connected_at",
            "watcher_uptime_seconds",
            "last_watcher_client_ref",
            "watcher_absent_since",
            "watcher_absent_seconds",
            "watcher_recovered_after_seconds",
        ):
            target.pop(key, None)
        target["watcher_client_count"] = 0
        target["watcher_state"] = "waiting"
        target["shadow_probe_settling"] = True
        if raw_count > 0:
            target["shadow_probe_settling_client_count"] = raw_count

    def _watcher_recovery_matches_current_probe_window(
        self,
        target: Dict[str, Any],
        watched: Dict[str, Any],
        config: Dict[str, Any],
        *,
        reason: str,
        recovery_age: Any,
    ) -> bool:
        if reason != "blank" and reason not in MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS:
            return False
        try:
            probe_started = float(target.get("active_probe_started_at"))
            watched_probe_started = float(watched.get("active_probe_started_at"))
            age = float(recovery_age)
        except (TypeError, ValueError):
            return False
        if abs(watched_probe_started - probe_started) > 1.0:
            return False
        # Bounded Shadow probes intentionally close and reopen the watcher
        # connection so ffmpeg can flush media-fault lines. Dispatcharr does
        # not always expose watcher connected_at. Only recoveries attached to
        # the same active probe window are treated as our own probe rollover;
        # stale or external watcher recoveries still guard the switch.
        window = self._probe_analysis_window_seconds(config) + float(config.get("watch_gap_seconds", 1)) + 1.0
        return 0.0 <= age <= window

    def _media_recovery_guard_bypass_details(
        self,
        target: Dict[str, Any],
        fresh_status: Dict[str, Any],
        config: Dict[str, Any],
        *,
        reason: str,
        guard_details: Dict[str, Any],
        confirmed_count: int,
        required_confirmations: int,
        require_confirmed: bool,
    ) -> Optional[Dict[str, Any]]:
        if reason not in MEDIA_FAULT_RECOVERY_GUARD_BYPASS_REASONS:
            return None
        if config.get("watch_mode") != "continuous":
            return None
        if not config.get("next_stream_pre_probe_enabled"):
            return None
        if require_confirmed and confirmed_count < required_confirmations:
            return None
        if self._real_client_count(fresh_status, config, target) <= 0:
            return None

        target_stream_id = target.get("stream_id")
        fresh_stream_id = self._extract_stream_id(fresh_status) or target_stream_id
        if target_stream_id and fresh_stream_id != target_stream_id:
            return None

        details = dict(guard_details)
        guard_reason = guard_details.get("reason")
        details.update({
            "bypassed": True,
            "bypass_scope": "confirmed_media_fault",
            "guard_reason": guard_reason,
            "reason": reason,
            "pre_probe_required": True,
            "confirmations": confirmed_count,
            "required": required_confirmations,
            "current_stream_ref": _ref("stream", fresh_stream_id),
        })
        return details

    def _pending_media_recovery_guard_bypass_details(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        fresh_status: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        reason = (
            target.get("media_recovery_guard_reason")
            or (target.get("media_recovery_guard_bypass") or {}).get("reason")
        )
        if not reason:
            return None

        current_count = self._current_detection_count(channel_uuid, str(reason))
        guard_details = {
            "reason": "active_watcher_between_confirmations",
            "watcher_client_count": self._watcher_client_count(fresh_status, config),
        }
        fresh_details = self._watcher_client_details(fresh_status, config)
        if fresh_details.get("watcher_client_ref"):
            guard_details["watcher_client_ref"] = fresh_details.get("watcher_client_ref")
        required_confirmations = self._required_confirmations(
            config,
            str(reason),
            guard_details,
            target=target,
        )
        if current_count <= 0 or current_count >= required_confirmations:
            return None

        return self._media_recovery_guard_bypass_details(
            target,
            fresh_status,
            config,
            reason=str(reason),
            guard_details=guard_details,
            confirmed_count=current_count,
            required_confirmations=required_confirmations,
            require_confirmed=False,
        )

    def _guard_recent_watcher_recovery(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        fresh_status: Dict[str, Any],
        config: Dict[str, Any],
        *,
        reason: str,
    ) -> bool:
        guard_details = self._watcher_recovery_guard_details(
            channel_uuid,
            target,
            fresh_status,
            config,
            reason=reason,
        )
        if guard_details is None:
            return False

        self._record_watcher_recovery_guard(channel_uuid, target, guard_details, config)
        return True

    def _record_watcher_recovery_guard(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        guard_details: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._reset_detection_state(channel_uuid)
        self._record_event("watcher_recovery_guard", target, guard_details)
