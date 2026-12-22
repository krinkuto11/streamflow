"""Own probe admission, cancellation and result acceptance."""

from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, List, Optional

from apps.stream.shadow.common import DEFAULT_CONFIG, VIDEO_FAULT_CONFIRMATION_KEY, _ref, logger
from apps.stream.shadow.confirmation import ShadowConfirmationMixin
from apps.stream.shadow.continuous import ShadowContinuousProbeMixin
from apps.stream.shadow.watchers import ShadowWatcherMixin


class ShadowProbeMixin(ShadowConfirmationMixin, ShadowContinuousProbeMixin, ShadowWatcherMixin):
    def _probe_targets(
        self,
        udi: Any,
        targets: Iterable[Dict[str, Any]],
        config: Dict[str, Any],
        *,
        single_pass: bool = False,
        allow_orphaned_watcher_reprobe: bool = False,
    ) -> None:
        targets = list(targets)
        threads: List[threading.Thread] = []
        wait_for_probes = single_pass or not (
            config.get("watch_mode") == "continuous" and self._uses_default_blank_probe
        )
        for target in targets:
            channel_uuid = target["channel_uuid"]
            if target.get("viewer_left_grace_active") or int(target.get("real_client_count") or 0) <= 0:
                continue
            watcher_count = int(target.get("watcher_client_count") or 0)
            blocking_watcher_count = self._blocking_watcher_count(target, watcher_count)
            if blocking_watcher_count > 0:
                with self._lock:
                    probe_is_running = channel_uuid in self._active_probes
                if probe_is_running or not allow_orphaned_watcher_reprobe:
                    continue
                target["watcher_state"] = "orphaned"
                self._record_event(
                    "watcher_orphaned",
                    target,
                    {
                        "reason": "watcher_without_active_probe",
                        "watcher_client_count": watcher_count,
                        "blocking_watcher_count": blocking_watcher_count,
                        "action": "starting_recovery_probe",
                    },
                )
            if self._quality_checker_conflicts(target, config):
                self._record_event("quality_check_active", target, {})
                continue

            # Serialize admission with the launch and registration of a
            # persistent watcher, which temporarily releases the state lock.
            with self._config_mutation_lock, self._lock:
                if not self._config_snapshot_is_current_locked(config):
                    continue
                allowed, _reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    target,
                    self._config,
                )
                if not allowed:
                    continue
                if channel_uuid in self._active_probes:
                    continue
                # A manual scan may overlap the worker after discovery.
                if not self._watcher_slot_available_locked(channel_uuid):
                    continue
                cancel_event = threading.Event()
                self._active_probes.add(channel_uuid)
                self._probe_cancel_events[channel_uuid] = cancel_event

            try:
                thread = threading.Thread(
                    target=self._probe_target,
                    args=(udi, target, dict(config), single_pass, cancel_event),
                    name=f"ShadowBlankProbe-{channel_uuid[:8]}",
                    daemon=True,
                )
                thread.start()
            except Exception:
                with self._lock:
                    if self._probe_cancel_events.get(channel_uuid) is cancel_event:
                        self._probe_cancel_events.pop(channel_uuid, None)
                        self._active_probes.discard(channel_uuid)
                raise
            threads.append(thread)

        if wait_for_probes:
            for thread in threads:
                thread.join()

    def _probe_target(
        self,
        udi: Any,
        target: Dict[str, Any],
        config: Dict[str, Any],
        single_pass: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        channel_uuid = target["channel_uuid"]
        config = dict(config)
        probe_stop_event = cancel_event or self._stop_event
        config["_shadow_probe_cancel_event"] = probe_stop_event
        if (
            not single_pass
            and config.get("watch_mode") == "continuous"
            and self._uses_default_blank_probe
            and bool(str(config.get("watcher_api_key") or "").strip())
        ):
            config["_shadow_allow_viewer_left_grace"] = True
        try:
            while not (self._stop_event.is_set() or probe_stop_event.is_set()):
                should_continue = self._probe_target_once(udi, target, config)
                self._set_probe_state(channel_uuid, target, "settling")
                if single_pass:
                    break
                if not (
                    should_continue
                    and config.get("watch_mode") == "continuous"
                    and self._uses_default_blank_probe
                ):
                    break
                if self._stop_event.is_set() or probe_stop_event.is_set():
                    break

                fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                if self._real_client_count(fresh_status, config, target) <= 0:
                    self._handle_viewer_left_or_grace(channel_uuid, target, config, fresh_status)
                    break

                target = dict(target)
                target["real_client_count"] = self._real_client_count(fresh_status, config, target)
                viewer_output_format = self._real_viewer_output_format(fresh_status, config)
                if viewer_output_format:
                    target["viewer_output_format"] = viewer_output_format
                watcher_details = self._watcher_client_details(fresh_status, config)
                target.update(watcher_details)
                watcher_count = int(target.get("watcher_client_count") or 0)
                if self._is_low_impact_probe_client_settling(
                    channel_uuid,
                    target,
                    fresh_status,
                    config,
                    watcher_count,
                ):
                    self._mark_shadow_probe_client_settling(target, watcher_count)
                    watcher_count = 0
                else:
                    target["watcher_state"] = (
                        "watching"
                        if watcher_count > 0
                        else ("reconnecting" if self._persistent_watcher_configured(config) else "waiting")
                    )
                stream_id = self._extract_stream_id(fresh_status) or target.get("stream_id")
                target["stream_id"] = stream_id
                target["stream_ref"] = _ref("stream", stream_id)
                with self._lock:
                    snapshot_is_current = self._config_snapshot_is_current_locked(config)
                    allowed, _reason = self._target_allowed_by_config_locked(
                        channel_uuid,
                        target,
                        self._config,
                    )
                    if (
                        not snapshot_is_current
                        or not allowed
                        or self._probe_cancelled(config)
                    ):
                        break
                    if watcher_count > 0:
                        self._watcher_absences.pop(channel_uuid, None)
                    self._watched[channel_uuid] = dict(target)
                blocking_watcher_count = self._blocking_watcher_count(target, watcher_count)
                if self._has_pending_detection(channel_uuid) and blocking_watcher_count <= 0:
                    release = self._wait_for_channel_probe_client_release(
                        udi,
                        target,
                        config,
                        initial_status=fresh_status,
                        stop_event=probe_stop_event,
                    )
                    if release["released"]:
                        watcher_count = 0
                        blocking_watcher_count = 0
                    elif release["reason"] == "viewer_left":
                        self._handle_viewer_left_or_grace(
                            channel_uuid,
                            target,
                            config,
                            release.get("status") or fresh_status,
                        )
                        break
                    elif release["reason"] == "timeout":
                        self._record_event(
                            "watcher_release_timeout",
                            target,
                            {
                                "reason": "pending_confirmation",
                                "waited_seconds": release["waited_seconds"],
                                "watcher_client_count": release["watcher_client_count"],
                            },
                        )
                        break
                    else:
                        break
                if blocking_watcher_count > 0:
                    if self._watcher_status_has_current_probe_client(target, fresh_status, config):
                        release = self._wait_for_channel_probe_client_release(
                            udi,
                            target,
                            config,
                            initial_status=fresh_status,
                            stop_event=probe_stop_event,
                        )
                        if release["released"]:
                            if probe_stop_event.wait(float(config.get("watch_gap_seconds", 1))):
                                break
                            continue
                        if release["reason"] == "viewer_left":
                            self._handle_viewer_left_or_grace(
                                channel_uuid,
                                target,
                                config,
                                release.get("status") or fresh_status,
                            )
                        elif release["reason"] == "timeout":
                            self._record_event(
                                "watcher_release_timeout",
                                target,
                                {
                                    "reason": "probe_rollover",
                                    "waited_seconds": release["waited_seconds"],
                                    "watcher_client_count": release["watcher_client_count"],
                                },
                            )
                        if probe_stop_event.is_set() or self._stop_event.is_set():
                            break
                        break
                    bypass_details = self._pending_media_recovery_guard_bypass_details(
                        channel_uuid,
                        target,
                        fresh_status,
                        config,
                    )
                    if bypass_details is not None:
                        release = self._wait_for_channel_probe_client_release(
                            udi,
                            target,
                            config,
                            initial_status=fresh_status,
                            stop_event=probe_stop_event,
                        )
                        if not release["released"]:
                            if release["reason"] == "viewer_left":
                                self._handle_viewer_left_or_grace(
                                    channel_uuid,
                                    target,
                                    config,
                                    release.get("status") or fresh_status,
                                )
                            elif release["reason"] == "timeout":
                                self._record_event(
                                    "watcher_release_timeout",
                                    target,
                                    {
                                        "reason": "media_recovery_confirmation",
                                        "waited_seconds": release["waited_seconds"],
                                        "watcher_client_count": release["watcher_client_count"],
                                    },
                                )
                            break
                        target["media_recovery_guard_bypass"] = bypass_details
                        target["media_recovery_guard_observed"] = bypass_details
                        self._record_event("watcher_recovery_observed", target, bypass_details)
                        if probe_stop_event.wait(float(config.get("watch_gap_seconds", 1))):
                            break
                        continue
                    guard_details = {
                        "reason": "active_watcher_between_confirmations",
                        "watcher_client_count": watcher_count,
                        "blocking_watcher_count": blocking_watcher_count,
                    }
                    if target.get("watcher_client_ref"):
                        guard_details["watcher_client_ref"] = target.get("watcher_client_ref")
                    self._record_watcher_recovery_guard(channel_uuid, target, guard_details, config)
                    break

                delay = self._continuous_probe_delay_seconds(channel_uuid, config)
                self._set_probe_state(
                    channel_uuid,
                    target,
                    "waiting",
                    next_probe_at=self.clock() + max(0.0, delay),
                )
                if delay > 0:
                    if probe_stop_event.wait(delay):
                        break
        finally:
            with self._lock:
                registered_event = self._probe_cancel_events.get(channel_uuid)
                service_stopped_probe = (
                    cancel_event is not None
                    and cancel_event in self._service_stop_probe_events
                )
                if cancel_event is not None:
                    self._service_stop_probe_events.discard(cancel_event)
                if cancel_event is None or registered_event is cancel_event:
                    self._probe_cancel_events.pop(channel_uuid, None)
                    self._active_probes.discard(channel_uuid)
                    if service_stopped_probe:
                        self._watched.pop(channel_uuid, None)
                        self._watcher_absences.pop(channel_uuid, None)
                        self._viewer_absences.pop(channel_uuid, None)
                    else:
                        watched = self._watched.get(channel_uuid)
                        if watched is not None:
                            watched["probe_state"] = "idle"
                            watched["probe_active"] = False
                            watched.pop("active_probe_started_at", None)
                            watched.pop("next_probe_at", None)

    def _cancel_active_probe(self, channel_uuid: str) -> bool:
        with self._lock:
            cancel_event = self._probe_cancel_events.get(str(channel_uuid))
        if cancel_event is None:
            return False
        cancel_event.set()
        return True

    def _probe_cancelled(self, config: Dict[str, Any]) -> bool:
        cancel_event = config.get("_shadow_probe_cancel_event")
        if cancel_event is not None and (
            self._stop_event.is_set()
            or bool(hasattr(cancel_event, "is_set") and cancel_event.is_set())
        ):
            return True
        return self._provider_preemption_requested(config)

    @staticmethod
    def _provider_viewer_preempted(config: Dict[str, Any]) -> bool:
        state = config.get("_shadow_provider_preemption_state")
        return bool(isinstance(state, dict) and state.get("viewer_preempted"))

    def _provider_preemption_requested(self, config: Dict[str, Any]) -> bool:
        if self._provider_viewer_preempted(config):
            return True
        preempt_check = config.get("_shadow_provider_preempt_check")
        if not callable(preempt_check):
            return False
        try:
            should_preempt = bool(preempt_check())
        except Exception as exc:
            logger.warning(
                "Shadow provider viewer-preemption check failed (%s)",
                type(exc).__name__,
            )
            return False
        if should_preempt:
            state = config.get("_shadow_provider_preemption_state")
            if isinstance(state, dict):
                state["viewer_preempted"] = True
        return should_preempt

    def _set_probe_state(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        state: str,
        *,
        next_probe_at: Optional[float] = None,
    ) -> None:
        target["probe_state"] = state
        target["probe_active"] = state in {"probing", "settling"}
        if next_probe_at is None:
            target.pop("next_probe_at", None)
        else:
            target["next_probe_at"] = next_probe_at
        with self._lock:
            watched = self._watched.get(channel_uuid)
            if watched is None:
                return
            watched["probe_state"] = target["probe_state"]
            watched["probe_active"] = target["probe_active"]
            if (
                target.get("active_probe_started_at") is not None
                and watched.get("watcher_recovered_after_seconds") is None
            ):
                watched["active_probe_started_at"] = target["active_probe_started_at"]
            if next_probe_at is None:
                watched.pop("next_probe_at", None)
            else:
                watched["next_probe_at"] = next_probe_at

    def _continuous_probe_delay_seconds(self, channel_uuid: str, config: Dict[str, Any]) -> float:
        """Space out clean continuous probes so Shadow does not become load-bearing.

        Once a media fault is pending, use the normal watch gap so confirmations
        still happen quickly. Healthy channels use a longer cadence to avoid
        acting like a permanent second viewer/provider session.
        """
        if self._has_pending_detection(channel_uuid):
            return float(config.get("watch_gap_seconds") or DEFAULT_CONFIG["watch_gap_seconds"])
        return float(
            config.get("continuous_probe_interval_seconds")
            or DEFAULT_CONFIG["continuous_probe_interval_seconds"]
        )

    def _has_pending_detection(self, channel_uuid: str) -> bool:
        prefixes = (
            f"{channel_uuid}:",
            self._detection_count_key(channel_uuid, VIDEO_FAULT_CONFIRMATION_KEY),
        )
        with self._lock:
            if int(self._blank_counts.get(channel_uuid) or 0) > 0:
                return True
            for key, count in self._blank_counts.items():
                key_text = str(key)
                if key_text in prefixes or key_text.startswith(prefixes[0]):
                    if int(count or 0) > 0:
                        return True
        return False

    def _probe_target_once(self, udi: Any, target: Dict[str, Any], config: Dict[str, Any]) -> bool:
        channel_uuid = target["channel_uuid"]
        try:
            if self._probe_cancelled(config):
                return False
            target.pop("media_recovery_guard_reason", None)
            target.pop("media_recovery_guard_bypass", None)
            target["active_probe_started_at"] = self.clock()
            self._set_probe_state(channel_uuid, target, "probing")
            proxy_url = self._channel_proxy_url(channel_uuid, target.get("viewer_output_format"))
            media_probe_url, media_probe_source = self._media_probe_url(udi, target, proxy_url)
            media_probe_config = dict(config)
            if media_probe_source == "stream_url":
                media_probe_config["watcher_api_key"] = ""
            target["media_probe_source"] = media_probe_source
            use_continuous_blank_probe = (
                config.get("watch_mode") == "continuous"
                and self._uses_default_blank_probe
            )
            if use_continuous_blank_probe:
                result = self._run_blank_probe_until_viewer_left(
                    media_probe_url,
                    media_probe_config,
                    udi,
                    target,
                    continuous=not bool(media_probe_config.get("loop_detection_enabled")),
                )
            else:
                result = self.blank_probe(media_probe_url, media_probe_config)
            if self._probe_cancelled(config):
                return False
            blank = bool(result.get("blank_detected"))
            freeze = bool(result.get("freeze_detected"))
            solid_color = bool(result.get("solid_color_detected"))
            no_decodable_frames = bool(result.get("no_decodable_frames_detected"))
            garbled_audio = bool(
                config.get("garbled_audio_detection_enabled")
                and result.get("garbled_audio_detected")
            )
            silent_audio = bool(
                config.get("silent_audio_detection_enabled")
                and result.get("silent_audio_detected")
            )
            offline_image = bool(
                config.get("offline_image_detection_enabled")
                and result.get("offline_image_detected")
            )
            freeze_audio_present = bool(
                config.get("watch_mode") == "continuous"
                and freeze
                and result.get("audio_stream_present") is True
            )
            loop = False
            detection_reason = next(
                (
                    reason
                    for reason, detected in (
                        ("blank", blank),
                        ("offline_image", offline_image),
                        ("solid_color", solid_color),
                        ("freeze", freeze),
                        ("no_decodable_frames", no_decodable_frames),
                        ("garbled_audio", garbled_audio),
                        ("silent_audio", silent_audio),
                    )
                    if detected
                ),
                "",
            )
            target["last_probe"] = {
                "started_at": target.get("active_probe_started_at"),
                "completed_at": self.clock(),
                "blank_detected": blank,
                "blank_ratio": result.get("blank_ratio"),
                "blank_duration_secs": result.get("blank_duration_secs"),
                "freeze_detected": freeze,
                "freeze_ratio": result.get("freeze_ratio"),
                "freeze_duration_secs": result.get("freeze_duration_secs"),
                "solid_color_detected": solid_color,
                "solid_color_duration_secs": result.get("solid_color_duration_secs"),
                "solid_color_normalized_entropy_max": result.get("solid_color_normalized_entropy_max"),
                "solid_color_sample_count": result.get("solid_color_sample_count"),
                "no_decodable_frames_detected": no_decodable_frames,
                "no_decodable_frames_duration_secs": result.get("no_decodable_frames_duration_secs"),
                "no_decodable_frames_error": result.get("no_decodable_frames_error"),
                "garbled_audio_detected": garbled_audio,
                "garbled_audio_error_count": result.get("garbled_audio_error_count"),
                "garbled_audio_error": result.get("garbled_audio_error"),
                "silent_audio_detected": silent_audio,
                "silent_audio_duration_secs": result.get("silent_audio_duration_secs"),
                "silent_audio_noise_db": result.get("silent_audio_noise_db"),
                "audio_stream_present": result.get("audio_stream_present"),
                "offline_image_detected": offline_image,
                "offline_image_hash": result.get("offline_image_hash"),
                "offline_image_distance": result.get("offline_image_distance"),
                "media_probe_source": media_probe_source,
                "loop_probe_ran": bool(result.get("loop_probe_ran")),
                "loop_detected": loop,
                "loop_duration_secs": result.get("loop_duration_secs"),
                "loop_frames_processed": result.get("loop_frames_processed"),
                "loop_probe_error": result.get("loop_probe_error"),
                "loop_probe_sliced": bool(result.get("loop_probe_sliced")),
                "freeze_audio_present": freeze_audio_present,
                "freeze_suppressed_audio_present": False,
            }
            target["last_probe_thresholds"] = self._detection_thresholds(config)

            if result.get("viewer_left"):
                fresh_status = {}
            else:
                fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
            if self._probe_cancelled(config):
                return False

            if result.get("viewer_left") or self._real_client_count(fresh_status, config, target) <= 0:
                self._handle_viewer_left_or_grace(channel_uuid, target, config, fresh_status)
                return False

            if self._discard_probe_after_stream_change(target, fresh_status, config=config):
                return True

            if not detection_reason:
                loop_result = self._run_loop_probe_if_enabled(media_probe_url, target, media_probe_config, udi=udi)
                if self._probe_cancelled(config):
                    return False
                if loop_result:
                    result.update(loop_result)
                    loop = bool(loop_result.get("loop_detected"))
                    target["last_probe"].update({
                        "loop_probe_ran": bool(loop_result.get("loop_probe_ran")),
                        "loop_detected": loop,
                        "loop_duration_secs": loop_result.get("loop_duration_secs"),
                        "loop_frames_processed": loop_result.get("loop_frames_processed"),
                        "loop_probe_error": loop_result.get("loop_probe_error"),
                        "loop_probe_sliced": bool(loop_result.get("loop_probe_sliced")),
                    })
                    if loop_result.get("viewer_left"):
                        self._handle_viewer_left_or_grace(channel_uuid, target, config)
                        return False
                    if loop:
                        detection_reason = "loop"
                    fresh_status = self._find_status_for_target(udi.get_proxy_status() or {}, target)
                    if self._real_client_count(fresh_status, config, target) <= 0:
                        self._handle_viewer_left_or_grace(channel_uuid, target, config, fresh_status)
                        return False
                    if self._discard_probe_after_stream_change(target, fresh_status, config=config):
                        return True

            if not detection_reason:
                if self._probe_cancelled(config):
                    return False
                preserved_pending = self._reset_blank_count_after_probe_ok(channel_uuid, config)
                self._clear_switch_attempts(channel_uuid)
                target.pop("media_recovery_guard_observed", None)
                probe_details = dict(target["last_probe"])
                if preserved_pending:
                    probe_details["preserved_pending_detection"] = preserved_pending
                self._record_event("probe_ok", target, probe_details)
                return True

            cooldown_remaining = self._cooldown_remaining(channel_uuid)
            if cooldown_remaining > 0:
                self._reset_blank_count(channel_uuid)
                self._record_event(
                    "cooldown",
                    target,
                    {
                        "cooldown_seconds": cooldown_remaining,
                        "reason": detection_reason,
                    },
                )
                return True

            guard_details = self._watcher_recovery_guard_details(
                channel_uuid,
                target,
                fresh_status,
                config,
                reason=detection_reason,
            )
            confirmations = self._required_confirmations(
                config,
                detection_reason,
                guard_details,
                target=target,
            )
            if self._probe_cancelled(config):
                return False
            recovery_guard_bypass: Optional[Dict[str, Any]] = None
            if guard_details is not None:
                next_count = self._current_detection_count(channel_uuid, detection_reason) + 1
                recovery_guard_bypass = self._media_recovery_guard_bypass_details(
                    target,
                    fresh_status,
                    config,
                    reason=detection_reason,
                    guard_details=guard_details,
                    confirmed_count=next_count,
                    required_confirmations=confirmations,
                    require_confirmed=False,
                )
                if recovery_guard_bypass is None:
                    self._record_watcher_recovery_guard(channel_uuid, target, guard_details, config)
                    return False
                target["media_recovery_guard_reason"] = detection_reason
                target["media_recovery_guard_bypass"] = recovery_guard_bypass

            blank_count = self._increment_blank_count(channel_uuid, detection_reason)
            if blank_count < confirmations:
                pending_details = {
                    "confirmations": blank_count,
                    "required": confirmations,
                    "reason": detection_reason,
                }
                if recovery_guard_bypass:
                    pending_details["recovery_guard"] = recovery_guard_bypass
                self._record_event(
                    f"{detection_reason}_pending",
                    target,
                    pending_details,
                )
                return True

            if self._probe_cancelled(config):
                return False
            self._handle_confirmed_blank(udi, target, config, reason=detection_reason)
            return False
        except Exception:
            logger.error(
                f"Shadow blank monitor probe failed for {_ref('channel', channel_uuid)}",
                exc_info=True,
            )
            return False

    def _discard_probe_after_stream_change(
        self,
        target: Dict[str, Any],
        fresh_status: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if config is not None and self._probe_cancelled(config):
            return True
        previous_stream_id = target.get("stream_id")
        observed_stream_id = self._extract_stream_id(fresh_status)
        if (
            previous_stream_id is None
            or observed_stream_id is None
            or str(previous_stream_id) == str(observed_stream_id)
        ):
            return False

        channel_uuid = str(target.get("channel_uuid") or "")
        previous_stream_ref = target.get("stream_ref") or _ref("stream", previous_stream_id)
        observed_stream_ref = _ref("stream", observed_stream_id)
        event_target = dict(target)
        event_target["stream_id"] = previous_stream_id
        event_target["stream_ref"] = previous_stream_ref

        last_probe = dict(target.get("last_probe") or {})
        last_probe.update({
            "discarded": True,
            "discarded_reason": "stream_changed_during_probe",
            "observed_stream_ref": observed_stream_ref,
        })
        target["last_probe"] = last_probe
        target["stream_id"] = observed_stream_id
        target["stream_ref"] = observed_stream_ref

        self._reset_detection_state(channel_uuid)
        self._clear_cooldown(channel_uuid)

        with self._lock:
            watched = self._watched.get(channel_uuid) or {}
            already_observed = (
                watched.get("stream_id") is not None
                and str(watched.get("stream_id")) == str(observed_stream_id)
            )

        if config is not None and self._probe_cancelled(config):
            return True
        if not already_observed:
            self._record_event(
                "external_stream_change",
                event_target,
                {
                    "target_stream_ref": observed_stream_ref,
                    "observed_stream_ref": observed_stream_ref,
                    "switch_source": "external",
                    "switch_actor": "unknown",
                    "switch_actor_note": (
                        "Dispatcharr proxy status does not expose who changed "
                        "the active stream."
                    ),
                    "stream_change_source": "dispatcharr_proxy_status",
                    "probe_result_discarded": True,
                    "probe_discard_reason": "stream_changed_during_probe",
                    "operator_note": (
                        "Active stream changed while Shadow was probing. The mixed probe "
                        "result was discarded and the new stream will be probed cleanly."
                    ),
                },
            )

        with self._lock:
            allowed, _reason = self._target_allowed_by_config_locked(
                channel_uuid,
                target,
                self._config,
            )
            if not allowed or (config is not None and self._probe_cancelled(config)):
                return True
            current = dict(self._watched.get(channel_uuid) or {})
            current.update(target)
            if self._events and self._events[0].get("channel_ref") == target.get("channel_ref"):
                current["last_event"] = self._events[0]
            self._watched[channel_uuid] = current
        return True
