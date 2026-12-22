"""Act on a confirmed fault and verify the resulting switch."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from apps.stream.shadow.common import (
    POST_SWITCH_STATUS_SETTLE_SECONDS,
    PROBE_CLIENT_RELEASE_POLL_SECONDS,
    PROBE_CLIENT_RELEASE_STABLE_POLLS,
    PROBE_CLIENT_RELEASE_TIMEOUT_SECONDS,
    _ref,
    logger,
)
from apps.stream.shadow.preprobe import ShadowPreProbeMixin


class ShadowRecoveryMixin(ShadowPreProbeMixin):
    def _handle_confirmed_blank(self, udi: Any, target: Dict[str, Any], config: Dict[str, Any], *, reason: str = "blank") -> None:
        channel_uuid = target["channel_uuid"]
        if self._probe_cancelled(config):
            return
        fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
        if self._probe_cancelled(config):
            return
        if self._real_client_count(fresh_status, config, target) <= 0:
            self._handle_viewer_left_or_grace(channel_uuid, target, config, fresh_status)
            return

        reported_stream_id = self._extract_stream_id(fresh_status)
        fresh_stream_id = reported_stream_id or target.get("stream_id")
        guard_details = self._watcher_recovery_guard_details(
            channel_uuid,
            target,
            fresh_status,
            config,
            reason=reason,
        )
        recovery_guard_bypass: Optional[Dict[str, Any]] = None
        if guard_details is not None:
            current_count = self._current_detection_count(channel_uuid, reason)
            required_confirmations = self._required_confirmations(
                config,
                reason,
                guard_details,
                target=target,
            )
            recovery_guard_bypass = self._media_recovery_guard_bypass_details(
                target,
                fresh_status,
                config,
                reason=reason,
                guard_details=guard_details,
                confirmed_count=current_count,
                required_confirmations=required_confirmations,
                require_confirmed=True,
            )
            if recovery_guard_bypass is None:
                self._record_watcher_recovery_guard(channel_uuid, target, guard_details, config)
                return
        else:
            observed_guard = target.get("media_recovery_guard_observed")
            if isinstance(observed_guard, dict) and observed_guard.get("reason") == reason:
                current_count = self._current_detection_count(channel_uuid, reason)
                required_confirmations = self._required_confirmations(
                    config,
                    reason,
                    observed_guard,
                    target=target,
                )
                recovery_guard_bypass = self._media_recovery_guard_bypass_details(
                    target,
                    fresh_status,
                    config,
                    reason=reason,
                    guard_details=observed_guard,
                    confirmed_count=current_count,
                    required_confirmations=required_confirmations,
                    require_confirmed=True,
                )
                if recovery_guard_bypass is not None:
                    recovery_guard_bypass["observed_between_confirmations"] = True

        if target.get("stream_id") and fresh_stream_id != target.get("stream_id"):
            self._reset_blank_count(channel_uuid)
            self._clear_switch_attempts(channel_uuid)
            self._record_event(
                "stale_stream_guard",
                target,
                {
                    "reason": reason,
                    "current_stream_ref": _ref("stream", fresh_stream_id),
                },
            )
            return

        if self._loop_switch_pre_probe_required(config, reason):
            self._set_cooldown(channel_uuid, config)
            self._reset_blank_count(channel_uuid)
            self._record_event(
                "loop_pre_probe_required",
                target,
                {
                    "reason": reason,
                    "next_stream_pre_probe_enabled": False,
                    "operator_action": "enable_next_stream_pre_probe",
                },
            )
            return

        if not self._switch_allowed(channel_uuid, config):
            self._record_event("switch_rate_limited", target, {"reason": reason})
            return

        attempted_targets = self._attempted_switch_targets(channel_uuid, fresh_stream_id)
        if config.get("next_stream_pre_probe_enabled"):
            alternative, pre_probe_details = self._choose_preprobed_alternative_stream(
                udi,
                target,
                config,
                fresh_stream_id,
                excluded_stream_ids=attempted_targets,
                reason=reason,
            )
        else:
            resolved_channel_id = self._resolve_channel_id(
                udi,
                target.get("channel_id"),
                channel_uuid=target.get("channel_uuid"),
                current_stream_id=fresh_stream_id,
                previous_target=target,
            )
            if resolved_channel_id is not None and target.get("channel_id") != resolved_channel_id:
                target["channel_id"] = resolved_channel_id
                target["channel_ref"] = _ref("channel", resolved_channel_id)
            alternative = self._choose_alternative_stream(
                udi,
                resolved_channel_id,
                fresh_stream_id,
                excluded_stream_ids=attempted_targets,
            )
            pre_probe_details = None
        if self._probe_cancelled(config):
            return
        if not alternative:
            self._set_cooldown(channel_uuid, config)
            self._reset_blank_count(channel_uuid)
            details = {"reason": reason}
            if pre_probe_details:
                details["pre_probe"] = pre_probe_details
                self._record_pre_probe_metric(
                    "switch_prevented_by_preprobe",
                    target,
                    pre_probe_details,
                )
            self._record_event("no_alternative", target, details)
            return

        event_origin_stream_id = fresh_stream_id
        origin_stream_source = "dispatcharr_proxy_status"
        if pre_probe_details:
            inferred_origin_stream_id = pre_probe_details.pop(
                "_inferred_origin_stream_id",
                None,
            )
            if inferred_origin_stream_id is not None:
                event_origin_stream_id = int(inferred_origin_stream_id)
                origin_stream_source = "content_matching_preprobe"
            elif pre_probe_details.get("reported_current_reprobe"):
                origin_stream_source = "dispatcharr_proxy_status_stale_unresolved"

        switch_details = {
            "target_stream_ref": _ref("stream", alternative),
            "reason": reason,
            "origin_stream_source": origin_stream_source,
        }
        if pre_probe_details:
            switch_details["pre_probe"] = pre_probe_details
        if recovery_guard_bypass:
            switch_details["recovery_guard"] = recovery_guard_bypass

        if config.get("dry_run"):
            with self._config_mutation_lock:
                with self._lock:
                    snapshot_is_current = self._config_snapshot_is_current_locked(config)
                    allowed, _reason = self._target_allowed_by_config_locked(
                        channel_uuid,
                        target,
                        self._config,
                    )
                    cancelled = self._probe_cancelled(config)
                if not snapshot_is_current or not allowed or cancelled:
                    return
                self._set_cooldown(channel_uuid, config)
                self._record_event(
                    "dry_run_switch",
                    target,
                    switch_details,
                )
            return

        # Proxy status can update the shared watched target to the selected
        # stream while post-switch verification is still running. Preserve the
        # faulting stream for an accurate switch audit trail.
        switch_event_target = dict(target)
        switch_event_target["stream_id"] = event_origin_stream_id
        switch_event_target["stream_ref"] = _ref("stream", event_origin_stream_id)
        switch_details["origin_stream_ref"] = switch_event_target["stream_ref"]

        switch_details["switch_channel_ref"] = _ref("channel", channel_uuid)
        # Verification may take tens of seconds. Keep the order seen at the
        # switch so the later channel read can detect concurrent edits.
        assignment = None
        generation = self._shadow_switch_generation
        demote = (
            config.get("demote_faulty_stream_on_switch")
            and origin_stream_source != "dispatcharr_proxy_status_stale_unresolved"
        )
        if demote and reported_stream_id is not None:
            try:
                channel = udi.get_channel_by_id(switch_event_target["channel_id"])
                if (
                    channel
                    and channel.get("id") == switch_event_target["channel_id"]
                    and channel.get("uuid") == channel_uuid
                ):
                    assignment = list(channel.get("streams") or [])
            except Exception:
                # Missing metadata must not prevent recovery of live playback.
                logger.warning("Cannot snapshot stream order for %s", switch_details["switch_channel_ref"])
        # Dispatcharr's change_stream route is UUID-based even though proxy
        # status also carries StreamFlow's numeric channel id.
        switch_channel_id = channel_uuid or target.get("channel_id")
        api_success = self._switch_stream_with_config_fence(
            switch_channel_id,
            alternative,
            channel_uuid=channel_uuid,
            target=target,
            config=config,
            origin_stream_id=fresh_stream_id,
            event_target=switch_event_target,
            event_details=switch_details,
        )
        if api_success is None:
            return
        if self._probe_cancelled(config):
            return
        observed_stream_id: Optional[int] = None
        verification_details: Dict[str, Any] = {}
        success = api_success
        if api_success and self._uses_default_switch_stream:
            success, observed_stream_id, verification_details = self._verify_active_stream_after_switch(
                udi,
                target,
                alternative,
                config,
                require_proxy_probe=bool(
                    pre_probe_details and pre_probe_details.get("reported_current_reprobe")
                ),
            )
        if self._probe_cancelled(config):
            return
        self._reset_blank_count(channel_uuid)
        if api_success and not success:
            self._set_cooldown(channel_uuid, config)
        switch_details["switch_api_success"] = api_success
        if observed_stream_id is not None:
            switch_details["observed_stream_ref"] = _ref("stream", observed_stream_id)
        if verification_details:
            verification_details = dict(verification_details)
            verification_details.pop("accepted", None)
            switch_details.update(verification_details)
        if success and demote:
            # Proxy output can recover without a confirmed change to the
            # requested ID. That is a playback success, but not proof that
            # the origin stream is no longer the active source.
            switch_details["origin_stream_demoted"] = bool(
                observed_stream_id == alternative
                and assignment
                and alternative in assignment
                and alternative != event_origin_stream_id
                and self._demote_faulty_stream(
                    switch_event_target.get("channel_id"),
                    event_origin_stream_id,
                    reason,
                    channel_uuid=channel_uuid,
                    target=target,
                    config=config,
                    expected_stream_ids=assignment,
                    generation=generation,
                )
            )
        self._record_event(
            "switch_success" if success else "switch_failed",
            switch_event_target,
            {
                **switch_details,
                "post_switch_verification": bool(success),
            },
        )

    def _demote_faulty_stream(
        self,
        channel_id: Any,
        stream_id: Any,
        reason: str,
        *,
        channel_uuid: Any,
        target: Dict[str, Any],
        config: Dict[str, Any],
        expected_stream_ids: List[int],
        generation: int,
    ) -> bool:
        """Move the stream the monitor switched away from to the end of the channel.

        The next tune of the channel then no longer starts on the faulty
        stream. The stream is never removed, so a later quality check can
        promote it again once it recovers. The configuration, scope and
        cancellation are re-checked immediately before the write, and the write
        is refused if Dispatcharr's channel is not the one that was switched
        (UUID check). Returns True when Dispatcharr confirms the new order.
        """
        if not channel_uuid or any(type(sid) is not int or sid <= 0 for sid in (channel_id, stream_id)):
            return False

        def still_allowed() -> bool:
            with self._config_mutation_lock:
                with self._lock:
                    snapshot_is_current = self._config_snapshot_is_current_locked(config)
                    allowed, _reason = self._target_allowed_by_config_locked(
                        channel_uuid,
                        target,
                        self._config,
                    )
                    still_enabled = bool(self._config.get("demote_faulty_stream_on_switch"))
                    dry_run = bool(self._config.get("dry_run"))
                    cancelled = self._probe_cancelled(config)
                    same_channel = (
                        target.get("channel_id") == channel_id
                        and target.get("channel_uuid") == channel_uuid
                    )
            return bool(
                snapshot_is_current and allowed and still_enabled and not dry_run and not cancelled
                and same_channel and generation == self._shadow_switch_generation
            )

        try:
            from apps.core.api_utils import move_channel_stream_to_end

            if not still_allowed():
                return False
            # Dispatcharr I/O runs outside the monitor's locks so a slow
            # Dispatcharr cannot hold up switches on other channels, config
            # saves or shutdown. The config is checked again right before the
            # write.
            demoted = bool(move_channel_stream_to_end(
                channel_id,
                stream_id,
                expected_channel_uuid=channel_uuid,
                expected_stream_ids=expected_stream_ids,
                before_write=still_allowed,
            ))
            if demoted:
                logger.info(
                    "Shadow monitor moved faulty %s to the end of %s after %s",
                    _ref("stream", stream_id),
                    _ref("channel", channel_id),
                    reason,
                )
            return demoted
        except Exception as exc:
            logger.warning(
                "Shadow monitor could not demote faulty %s on %s: %s",
                _ref("stream", stream_id),
                _ref("channel", channel_id),
                exc,
            )
            return False

    def _switch_stream_with_config_fence(
        self,
        switch_channel_id: Any,
        stream_id: int,
        *,
        channel_uuid: str,
        target: Dict[str, Any],
        config: Dict[str, Any],
        origin_stream_id: Optional[int],
        event_target: Optional[Dict[str, Any]] = None,
        event_details: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """Linearize a recovery switch against config scope/exclusion writes."""
        with self._config_mutation_lock:
            with self._lock:
                snapshot_is_current = self._config_snapshot_is_current_locked(config)
                allowed, _reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    target,
                    self._config,
                )
                cancelled = self._probe_cancelled(config)
            if not snapshot_is_current or not allowed or cancelled:
                return None
            self._record_switch_attempt(channel_uuid, origin_stream_id, stream_id)
            api_success = bool(self.switch_stream(switch_channel_id, stream_id=stream_id))
            if api_success:
                self._record_successful_switch(channel_uuid, config)
            else:
                self._set_cooldown(channel_uuid, config)
            switch_attempt_ref = f"switch-{uuid.uuid4().hex}"
            if event_details is not None:
                # The caller records the final verification event from this
                # same dictionary.  A shared opaque reference lets status
                # distinguish an unresolved API completion from the normal
                # API-completed + verified audit pair.
                event_details["switch_attempt_ref"] = switch_attempt_ref
            completed_details = dict(event_details or {})
            completed_details.update({
                "switch_attempt_ref": switch_attempt_ref,
                "switch_api_success": api_success,
                "post_switch_verification": False,
                "post_switch_verification_pending": bool(
                    api_success and self._uses_default_switch_stream
                ),
            })
            self._record_event(
                "switch_api_completed",
                event_target or target,
                completed_details,
            )
            return api_success

    def _verify_active_stream_after_switch(
        self,
        udi: Any,
        target: Dict[str, Any],
        expected_stream_id: int,
        config: Dict[str, Any],
        *,
        require_proxy_probe: bool = False,
    ) -> tuple[bool, Optional[int], Dict[str, Any]]:
        verification_window_seconds = (
            45.0
            if self._normalize_proxy_output_format(target.get("viewer_output_format")) == "fmp4"
            else 35.0
        )
        verification_started = time.monotonic()
        deadline = verification_started + verification_window_seconds
        observed_stream_id: Optional[int] = None
        last_probe_details: Optional[Dict[str, Any]] = None
        proxy_probe_attempts = 0
        while time.monotonic() < deadline and not self._probe_cancelled(config):
            try:
                status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
            except Exception as exc:
                logger.warning(f"Shadow blank monitor switch verification status fetch failed: {exc}")
                status = {}
            stream_id = self._extract_stream_id(status)
            if stream_id is not None:
                observed_stream_id = stream_id
            status_matches = False
            try:
                status_matches = stream_id is not None and int(stream_id) == int(expected_stream_id)
            except (TypeError, ValueError):
                status_matches = False
            if status_matches and not require_proxy_probe:
                return True, observed_stream_id, {
                    "post_switch_verification_mode": "status_stream_id",
                }

            # Dispatcharr can switch the owner worker before its shared proxy
            # status exposes the new stream ID. Give that cheap status path a
            # short settle period, then verify the actual viewer output while
            # there is still enough time for a reconnect retry.
            settle_elapsed = time.monotonic() - verification_started
            should_probe_proxy = require_proxy_probe or settle_elapsed >= 3.0
            if should_probe_proxy:
                remaining_seconds = max(0.0, deadline - time.monotonic())
                probe_duration = self._post_switch_probe_duration_seconds(config)
                if remaining_seconds < probe_duration + 1.0:
                    break
                release = self._wait_for_channel_probe_client_release(
                    udi,
                    target,
                    config,
                    initial_status=status,
                    stop_event=config.get("_shadow_probe_cancel_event"),
                    max_wait_seconds=max(0.0, remaining_seconds - probe_duration - 1.0),
                )
                if not release["released"]:
                    if last_probe_details is None:
                        last_probe_details = {
                            "post_switch_verification_mode": "proxy_probe",
                            "post_switch_proxy_probe_accepted": False,
                            "post_switch_proxy_probe_attempts": proxy_probe_attempts,
                            "post_switch_proxy_release": {
                                "reason": release["reason"],
                                "waited_seconds": release["waited_seconds"],
                                "watcher_client_count": release["watcher_client_count"],
                            },
                        }
                    break
                proxy_probe_attempts += 1
                probe_details = self._verify_proxy_output_after_switch(
                    target,
                    config,
                    max_runtime_seconds=remaining_seconds,
                )
                last_probe_details = self._post_switch_verification_details(
                    observed_stream_id,
                    expected_stream_id,
                    verification_window_seconds,
                    probe_details,
                    require_proxy_probe=require_proxy_probe,
                )
                last_probe_details["post_switch_proxy_probe_attempts"] = proxy_probe_attempts
                if probe_details.get("accepted"):
                    return True, observed_stream_id, last_probe_details
            time.sleep(0.5)

        if self._probe_cancelled(config):
            return False, observed_stream_id, {
                "post_switch_verification_mode": "cancelled",
            }

        if last_probe_details is not None:
            return False, observed_stream_id, last_probe_details

        release = self._wait_for_channel_probe_client_release(
            udi,
            target,
            config,
            stop_event=config.get("_shadow_probe_cancel_event"),
            max_wait_seconds=PROBE_CLIENT_RELEASE_TIMEOUT_SECONDS,
        )
        if not release["released"]:
            return False, observed_stream_id, {
                "post_switch_verification_mode": "proxy_probe",
                "post_switch_proxy_probe_accepted": False,
                "post_switch_proxy_probe_attempts": proxy_probe_attempts,
                "post_switch_proxy_release": {
                    "reason": release["reason"],
                    "waited_seconds": release["waited_seconds"],
                    "watcher_client_count": release["watcher_client_count"],
                },
            }
        probe_details = self._verify_proxy_output_after_switch(target, config)
        details = self._post_switch_verification_details(
            observed_stream_id,
            expected_stream_id,
            verification_window_seconds,
            probe_details,
            require_proxy_probe=False,
        )
        return bool(probe_details.get("accepted")), observed_stream_id, details

    def _wait_for_channel_probe_client_release(
        self,
        udi: Any,
        target: Dict[str, Any],
        config: Dict[str, Any],
        *,
        initial_status: Optional[Dict[str, Any]] = None,
        stop_event: Optional[threading.Event] = None,
        max_wait_seconds: float = PROBE_CLIENT_RELEASE_TIMEOUT_SECONDS,
    ) -> Dict[str, Any]:
        """Wait until a closed Shadow proxy probe is absent for consecutive polls."""
        started = time.monotonic()
        deadline = started + max(0.0, float(max_wait_seconds))
        status = initial_status if isinstance(initial_status, dict) else None
        stable_absent_polls = 0
        watcher_count = 0
        blocker = stop_event or self._stop_event

        while True:
            if status is None:
                try:
                    status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                except Exception:
                    status = {}

            watcher_count = self._blocking_watcher_count(
                target,
                self._watcher_client_count(status, config),
            )
            if watcher_count <= 0:
                stable_absent_polls += 1
                if stable_absent_polls >= PROBE_CLIENT_RELEASE_STABLE_POLLS:
                    return {
                        "released": True,
                        "reason": "released",
                        "waited_seconds": round(max(0.0, time.monotonic() - started), 3),
                        "watcher_client_count": 0,
                        "status": status,
                    }
            else:
                stable_absent_polls = 0

            if self._real_client_count(status, config, target) <= 0:
                return {
                    "released": False,
                    "reason": "viewer_left",
                    "waited_seconds": round(max(0.0, time.monotonic() - started), 3),
                    "watcher_client_count": watcher_count,
                    "status": status,
                }

            now = time.monotonic()
            if now >= deadline:
                return {
                    "released": False,
                    "reason": "timeout",
                    "waited_seconds": round(max(0.0, now - started), 3),
                    "watcher_client_count": watcher_count,
                    "status": status,
                }

            wait_seconds = min(PROBE_CLIENT_RELEASE_POLL_SECONDS, max(0.0, deadline - now))
            if blocker.is_set():
                return {
                    "released": False,
                    "reason": "stopped",
                    "waited_seconds": round(max(0.0, time.monotonic() - started), 3),
                    "watcher_client_count": watcher_count,
                    "status": status,
                }
            time.sleep(wait_seconds)
            if blocker.is_set():
                return {
                    "released": False,
                    "reason": "stopped",
                    "waited_seconds": round(max(0.0, time.monotonic() - started), 3),
                    "watcher_client_count": watcher_count,
                    "status": status,
                }
            status = None

    @staticmethod
    def _post_switch_verification_details(
        observed_stream_id: Optional[int],
        expected_stream_id: int,
        verification_window_seconds: float,
        probe_details: Dict[str, Any],
        *,
        require_proxy_probe: bool,
    ) -> Dict[str, Any]:
        if observed_stream_id is None:
            return dict(probe_details)

        details: Dict[str, Any] = {
            "post_switch_verification_mode": "status_stream_id",
            "expected_stream_ref": _ref("stream", expected_stream_id),
            "post_switch_verification_window_seconds": int(verification_window_seconds),
        }
        try:
            status_matches = int(observed_stream_id) == int(expected_stream_id)
        except (TypeError, ValueError):
            status_matches = False
        if not status_matches:
            details["post_switch_status_mismatch"] = True
        if require_proxy_probe:
            details["post_switch_proxy_probe_required"] = True
        details.update(probe_details)
        if probe_details.get("accepted"):
            details["post_switch_verification_mode"] = "status_stream_id+proxy_probe"
        return details

    def _verify_proxy_output_after_switch(
        self,
        target: Dict[str, Any],
        config: Dict[str, Any],
        *,
        max_runtime_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        channel_uuid = target.get("channel_uuid")
        if not channel_uuid:
            return {
                "post_switch_verification_mode": "proxy_probe",
                "post_switch_proxy_probe": {"error": "missing_channel_uuid"},
            }
        try:
            url = self._channel_proxy_url(str(channel_uuid), target.get("viewer_output_format"))
        except Exception as exc:
            return {
                "post_switch_verification_mode": "proxy_probe",
                "post_switch_proxy_probe": {"error": str(exc)},
            }

        verify_config = dict(config)
        verify_config["probe_duration_seconds"] = self._post_switch_probe_duration_seconds(config)
        verify_config["loop_detection_enabled"] = False
        if max_runtime_seconds is not None:
            verify_config["_shadow_probe_subprocess_timeout_seconds"] = max(
                1.0,
                min(
                    float(max_runtime_seconds),
                    float(verify_config["probe_duration_seconds"]) + 3.0,
                ),
            )
            # The selected target was already checked directly by the enabled
            # next-stream pre-probe. Avoid spending another 15 seconds on an
            # offline-frame capture when this reconnect probe received no media.
            if config.get("next_stream_pre_probe_enabled"):
                verify_config["offline_image_detection_enabled"] = False
        try:
            result = self.blank_probe(url, verify_config)
        except Exception as exc:
            return {
                "post_switch_verification_mode": "proxy_probe",
                "post_switch_proxy_probe": {"error": str(exc)},
            }

        rejection_reason = self._pre_probe_rejection_reason(result)
        summary = {
            key: result.get(key)
            for key in (
                "blank_detected",
                "freeze_detected",
                "no_decodable_frames_detected",
                "garbled_audio_detected",
                "silent_audio_detected",
                "offline_image_detected",
                "probe_incomplete",
                "probe_elapsed_seconds",
                "probe_expected_duration_seconds",
                "probe_media_window_complete",
                "probe_media_duration_seconds",
                "decoded_video_frames",
                "probe_teardown_timeout",
                "timeout",
            )
            if key in result
        }
        if rejection_reason:
            summary["rejection_reason"] = rejection_reason
        return {
            "post_switch_verification_mode": "proxy_probe",
            "post_switch_proxy_probe": summary,
            "post_switch_proxy_probe_accepted": rejection_reason is None,
            "accepted": rejection_reason is None,
        }

    def _cooldown_remaining(self, channel_uuid: str) -> int:
        with self._lock:
            now = self.clock()
            until = self._cooldowns.get(channel_uuid, 0)
            if until <= now and channel_uuid in self._cooldowns:
                self._cooldowns.pop(channel_uuid, None)
                self._save_safety_state_locked()
                return 0
            return max(0, int(until - now))

    def _set_cooldown(self, channel_uuid: str, config: Dict[str, Any]) -> None:
        with self._lock:
            self._cooldowns[channel_uuid] = self.clock() + int(config["channel_cooldown_seconds"])
            self._save_safety_state_locked()

    def _clear_cooldown(self, channel_uuid: str) -> None:
        with self._lock:
            if self._cooldowns.pop(channel_uuid, None) is not None:
                self._save_safety_state_locked()

    def _record_successful_switch(
        self,
        channel_uuid: str,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._switch_history[channel_uuid].append(self.clock())
            if config is not None:
                self._cooldowns[channel_uuid] = (
                    self.clock() + int(config["channel_cooldown_seconds"])
                )
            self._save_safety_state_locked()

    def _attempted_switch_targets(
        self,
        channel_uuid: str,
        origin_stream_id: Optional[int],
    ) -> set[int]:
        if origin_stream_id is None:
            return set()
        try:
            origin = int(origin_stream_id)
        except (TypeError, ValueError):
            return set()
        with self._lock:
            entry = self._switch_attempts.get(channel_uuid) or {}
            if entry.get("origin_stream_id") != origin:
                return set()
            return {
                int(item)
                for item in entry.get("target_stream_ids", [])
                if item is not None and str(item).isdigit()
            }

    def _record_switch_attempt(
        self,
        channel_uuid: str,
        origin_stream_id: Optional[int],
        target_stream_id: Optional[int],
    ) -> None:
        if origin_stream_id is None or target_stream_id is None:
            return
        try:
            origin = int(origin_stream_id)
            target = int(target_stream_id)
        except (TypeError, ValueError):
            return
        with self._lock:
            entry = self._switch_attempts.get(channel_uuid)
            if not entry or entry.get("origin_stream_id") != origin:
                entry = {
                    "origin_stream_id": origin,
                    "target_stream_ids": [],
                    "recorded_at": self.clock(),
                }
                self._switch_attempts[channel_uuid] = entry
            else:
                entry["recorded_at"] = self.clock()
            targets = entry.setdefault("target_stream_ids", [])
            if target not in targets:
                targets.append(target)

    def _switch_attempt_matches(
        self,
        channel_uuid: str,
        origin_stream_id: Optional[int],
        target_stream_id: Optional[int],
    ) -> bool:
        try:
            target = int(target_stream_id) if target_stream_id is not None else None
        except (TypeError, ValueError):
            return False
        return target in self._attempted_switch_targets(channel_uuid, origin_stream_id)

    def _recent_switch_attempt_transition(
        self,
        channel_uuid: str,
        previous_stream_id: Optional[int],
        current_stream_id: Optional[int],
    ) -> bool:
        try:
            previous = int(previous_stream_id) if previous_stream_id is not None else None
            current = int(current_stream_id) if current_stream_id is not None else None
        except (TypeError, ValueError):
            return False
        if previous is None or current is None:
            return False
        with self._lock:
            entry = self._switch_attempts.get(channel_uuid) or {}
            try:
                recorded_at = float(entry.get("recorded_at"))
                origin = int(entry.get("origin_stream_id"))
            except (TypeError, ValueError):
                return False
            if self.clock() - recorded_at > POST_SWITCH_STATUS_SETTLE_SECONDS:
                return False
            targets = {
                int(item)
                for item in entry.get("target_stream_ids", [])
                if item is not None and str(item).isdigit()
            }
            return (
                (previous == origin and current in targets)
                or (current == origin and previous in targets)
            )

    def _clear_switch_attempts(self, channel_uuid: str) -> None:
        with self._lock:
            self._switch_attempts.pop(channel_uuid, None)

    def _switch_allowed(self, channel_uuid: str, config: Dict[str, Any]) -> bool:
        now = self.clock()
        with self._lock:
            history = self._switch_history[channel_uuid]
            pruned = False
            while history and now - history[0] > 3600:
                history.popleft()
                pruned = True
            if pruned:
                self._save_safety_state_locked()
            return len(history) < int(config["max_switches_per_hour"])
