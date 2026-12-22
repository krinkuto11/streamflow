"""Choose and check alternate sources under provider limits."""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

from apps.stream.shadow.common import (
    LOOP_SWITCH_REQUIRES_PRE_PROBE,
    PRE_PROBE_METRICS,
    _ref,
    logger,
)


class ShadowPreProbeMixin:
    def _ordered_alternative_streams(
        self,
        udi: Any,
        channel_id: Optional[int],
        current_stream_id: Optional[int],
        *,
        excluded_stream_ids: Optional[Iterable[int]] = None,
    ) -> List[int]:
        if channel_id is None:
            return []
        channel = udi.get_channel_by_id(channel_id) if hasattr(udi, "get_channel_by_id") else None
        stream_ids = list((channel or {}).get("streams") or [])
        if not stream_ids and hasattr(udi, "get_channel_streams"):
            stream_ids = [
                stream.get("id")
                for stream in (udi.get_channel_streams(channel_id) or [])
                if isinstance(stream, dict) and stream.get("id") is not None
            ]
        stream_ids = [int(item) for item in stream_ids if str(item).isdigit()]
        if len(stream_ids) <= 1:
            return []
        excluded = {
            int(item)
            for item in (excluded_stream_ids or [])
            if item is not None and str(item).isdigit()
        }
        if current_stream_id in stream_ids:
            index = stream_ids.index(current_stream_id)
            ordered = stream_ids[index + 1 :] + stream_ids[:index]
        else:
            ordered = stream_ids
        return [
            sid
            for sid in ordered
            if sid != current_stream_id and sid not in excluded
        ]

    def _choose_alternative_stream(
        self,
        udi: Any,
        channel_id: Optional[int],
        current_stream_id: Optional[int],
        *,
        excluded_stream_ids: Optional[Iterable[int]] = None,
    ) -> Optional[int]:
        return next(
            iter(
                self._ordered_alternative_streams(
                    udi,
                    channel_id,
                    current_stream_id,
                    excluded_stream_ids=excluded_stream_ids,
                )
            ),
            None,
        )

    @staticmethod
    def _loop_switch_pre_probe_required(config: Dict[str, Any], reason: str) -> bool:
        return (
            str(reason or "") == "loop"
            and LOOP_SWITCH_REQUIRES_PRE_PROBE
            and not bool(config.get("next_stream_pre_probe_enabled"))
        )

    @staticmethod
    def _loop_detection_gate_status(config: Dict[str, Any]) -> Dict[str, Any]:
        loop_enabled = bool(config.get("loop_detection_enabled"))
        pre_probe_enabled = bool(config.get("next_stream_pre_probe_enabled"))
        return {
            "enabled": loop_enabled,
            "active_real_viewer_required": True,
            "confirmation_required": True,
            "cooldown_required": True,
            "switch_rate_limit_required": True,
            "stale_stream_guard_required": True,
            "watcher_recovery_guard_required": True,
            "next_stream_pre_probe_required": LOOP_SWITCH_REQUIRES_PRE_PROBE,
            "next_stream_pre_probe_enabled": pre_probe_enabled,
            "switch_gate_satisfied": not (
                loop_enabled
                and LOOP_SWITCH_REQUIRES_PRE_PROBE
                and not pre_probe_enabled
            ),
        }

    def _choose_preprobed_alternative_stream(
        self,
        udi: Any,
        target: Dict[str, Any],
        config: Dict[str, Any],
        current_stream_id: Optional[int],
        *,
        excluded_stream_ids: Optional[Iterable[int]] = None,
        reason: str,
    ) -> tuple[Optional[int], Optional[Dict[str, Any]]]:
        if self._probe_cancelled(config):
            return None, None
        last_details: Optional[Dict[str, Any]] = None
        matching_fault_candidate_ids: List[int] = []
        channel_id = self._resolve_channel_id(
            udi,
            target.get("channel_id"),
            channel_uuid=target.get("channel_uuid"),
            current_stream_id=current_stream_id,
            previous_target=target,
        )
        if channel_id is not None and target.get("channel_id") != channel_id:
            target["channel_id"] = channel_id
            target["channel_ref"] = _ref("channel", channel_id)
        excluded = {
            int(item)
            for item in (excluded_stream_ids or [])
            if item is not None and str(item).isdigit()
        }
        candidate_ids = self._ordered_alternative_streams(
            udi,
            channel_id,
            current_stream_id,
            excluded_stream_ids=excluded_stream_ids,
        )
        # Dispatcharr can change the live fMP4 input on its owner worker while
        # proxy status still reports the previous stream ID. After every true
        # alternative has failed its pre-probe, retry the reported current
        # stream as a final recovery candidate. Its own pre-probe still has to
        # pass, and the resulting switch requires content verification.
        if (
            candidate_ids
            and current_stream_id is not None
            and int(current_stream_id) not in excluded
            and self._stream_for_id(udi, channel_id, int(current_stream_id)) is not None
        ):
            candidate_ids.append(int(current_stream_id))

        for candidate_id in candidate_ids:
            if self._probe_cancelled(config):
                return None, last_details
            candidate_ref = _ref("stream", candidate_id)
            candidate_stream = self._stream_for_id(udi, channel_id, candidate_id)
            candidate_url = self._stream_url(candidate_stream)
            configured_duration = int(config.get("next_stream_pre_probe_duration_seconds", 8))
            effective_duration = self._effective_pre_probe_duration_seconds(config)
            details: Dict[str, Any] = {
                "enabled": True,
                "target_stream_ref": candidate_ref,
                "duration_seconds": effective_duration,
            }
            if effective_duration != configured_duration:
                details["configured_duration_seconds"] = configured_duration
            if current_stream_id is not None and int(candidate_id) == int(current_stream_id):
                details["reported_current_reprobe"] = True
            if not candidate_url:
                if self._probe_cancelled(config):
                    return None, last_details
                details["result"] = "missing_url"
                self._record_pre_probe_metric("preprobe_skipped_missing_url", target, details)
                last_details = details
                self._record_event("pre_probe_unavailable", target, {**details, "reason": reason})
                continue

            provider_slot = self._acquire_pre_probe_provider_slot(udi, candidate_stream)
            if self._probe_cancelled(config):
                if provider_slot.get("acquired"):
                    self._release_pre_probe_provider_slot(provider_slot)
                return None, last_details
            details.update(provider_slot.get("details") or {})
            if not provider_slot.get("acquired"):
                details["result"] = "rejected"
                details["rejection_reason"] = provider_slot.get("reason") or "provider_capacity"
                details["slot_scope"] = self._pre_probe_slot_scope(details["rejection_reason"])
                self._record_pre_probe_metric(
                    self._pre_probe_slot_metric(details["rejection_reason"]),
                    target,
                    details,
                )
                last_details = details
                self._record_event("pre_probe_rejected", target, {**details, "reason": reason})
                continue

            self._record_pre_probe_metric("preprobe_attempted", target, details)
            probe_started = time.monotonic()
            probe_config = dict(config)
            provider_preempt_check = provider_slot.get("provider_preempt_check")
            if callable(provider_preempt_check):
                probe_config["_shadow_provider_preempt_check"] = provider_preempt_check
            provider_preemption_state = provider_slot.get("preemption_state")
            if isinstance(provider_preemption_state, dict):
                probe_config["_shadow_provider_preemption_state"] = provider_preemption_state
            try:
                probe_result = self._run_next_stream_pre_probe(
                    str(provider_slot.get("url") or candidate_url),
                    probe_config,
                    reason=reason,
                )
            finally:
                self._release_pre_probe_provider_slot(provider_slot)
            if self._probe_cancelled(config):
                return None, last_details
            rejection_reason = self._pre_probe_rejection_reason(probe_result)
            details["elapsed_ms"] = max(0, int((time.monotonic() - probe_started) * 1000))
            details.update({
                "result": "rejected" if rejection_reason else "ok",
                "rejection_reason": rejection_reason,
                "probe_incomplete": bool(probe_result.get("probe_incomplete")),
                "probe_elapsed_seconds": probe_result.get("probe_elapsed_seconds"),
                "probe_expected_duration_seconds": probe_result.get("probe_expected_duration_seconds"),
                "blank_detected": bool(probe_result.get("blank_detected")),
                "freeze_detected": bool(probe_result.get("freeze_detected")),
                "no_decodable_frames_detected": bool(probe_result.get("no_decodable_frames_detected")),
                "garbled_audio_detected": bool(probe_result.get("garbled_audio_detected")),
                "silent_audio_detected": bool(probe_result.get("silent_audio_detected")),
                "audio_stream_present": probe_result.get("audio_stream_present"),
                "offline_image_detected": bool(probe_result.get("offline_image_detected")),
                "loop_probe_ran": bool(probe_result.get("loop_probe_ran")),
                "loop_detected": bool(probe_result.get("loop_detected")),
                "loop_duration_secs": probe_result.get("loop_duration_secs"),
                "viewer_preempted": bool(probe_result.get("viewer_preempted")),
            })
            last_details = details
            if rejection_reason:
                if self._probe_cancelled(config):
                    return None, last_details
                if rejection_reason == "viewer_preempted":
                    details["slot_scope"] = self._pre_probe_slot_scope(rejection_reason)
                    self._record_pre_probe_metric(
                        self._pre_probe_slot_metric(rejection_reason),
                        target,
                        details,
                    )
                    self._record_event(
                        "pre_probe_rejected",
                        target,
                        {**details, "reason": reason},
                    )
                    continue
                if (
                    self._pre_probe_fault_matches_active_fault(
                        rejection_reason,
                        reason,
                    )
                    and current_stream_id is not None
                    and int(candidate_id) != int(current_stream_id)
                ):
                    matching_fault_candidate_ids.append(int(candidate_id))
                metric = "preprobe_timeout" if rejection_reason == "timeout" else "preprobe_rejected_media_fault"
                self._record_pre_probe_metric(metric, target, details)
                self._record_event("pre_probe_rejected", target, {**details, "reason": reason})
                continue
            if details.get("reported_current_reprobe"):
                details["reported_current_stream_ref"] = _ref("stream", current_stream_id)
                unique_fault_candidates = list(dict.fromkeys(matching_fault_candidate_ids))
                if len(unique_fault_candidates) == 1:
                    inferred_origin_stream_id = unique_fault_candidates[0]
                    details["_inferred_origin_stream_id"] = inferred_origin_stream_id
                    details["inferred_origin_stream_ref"] = _ref(
                        "stream",
                        inferred_origin_stream_id,
                    )
                    details["origin_inference"] = (
                        "single_preprobe_candidate_reproduced_active_fault"
                    )
                elif unique_fault_candidates:
                    details["origin_inference"] = "ambiguous_preprobe_fault_candidates"
                    details["matching_fault_candidate_count"] = len(unique_fault_candidates)
            if self._probe_cancelled(config):
                return None, last_details
            self._record_pre_probe_metric("preprobe_success", target, details)
            return candidate_id, details
        return None, last_details

    def _stream_for_id(self, udi: Any, channel_id: Optional[int], stream_id: int) -> Optional[Dict[str, Any]]:
        stream: Optional[Dict[str, Any]] = None
        if hasattr(udi, "get_stream_by_id"):
            stream = udi.get_stream_by_id(stream_id)
        if not stream and channel_id is not None and hasattr(udi, "get_channel_streams"):
            stream_ref = str(stream_id)
            stream = next(
                (
                    candidate
                    for candidate in (udi.get_channel_streams(channel_id) or [])
                    if isinstance(candidate, dict) and str(candidate.get("id") or "") == stream_ref
                ),
                None,
            )
        return stream if isinstance(stream, dict) else None

    @staticmethod
    def _stream_url(stream: Optional[Dict[str, Any]]) -> Optional[str]:
        if not isinstance(stream, dict):
            return None
        url = str(stream.get("url") or "").strip()
        return url or None

    @staticmethod
    def _stream_m3u_account_id(stream: Optional[Dict[str, Any]]) -> Optional[int]:
        if not isinstance(stream, dict):
            return None
        account_id = stream.get("m3u_account_id")
        if account_id in (None, ""):
            account_id = stream.get("m3u_account")
        try:
            return int(account_id) if account_id not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _acquire_pre_probe_provider_slot(
        self,
        udi: Any,
        stream: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        account_id = self._stream_m3u_account_id(stream)
        details: Dict[str, Any] = {"provider_limited": account_id is not None}
        if account_id is not None:
            details["m3u_account_ref"] = _ref("m3u_account", account_id)

        if account_id is None:
            return {
                "acquired": True,
                "reason": "custom_stream",
                "url": self._stream_url(stream),
                "details": details,
            }

        try:
            from apps.stream.concurrent_stream_limiter import (
                get_account_limiter,
                initialize_account_limits,
            )

            limiter = get_account_limiter()
            limiter.udi_manager = udi
            if hasattr(udi, "get_m3u_accounts"):
                accounts = udi.get_m3u_accounts() or []
                if accounts:
                    initialize_account_limits(accounts)

            acquired, limit_reason = limiter.acquire(account_id, timeout=0)
            if not acquired:
                details["provider_limit_reason"] = limit_reason
                return {
                    "acquired": False,
                    "reason": limit_reason or "provider_capacity",
                    "details": details,
                }

            profile_acquired = False
            profile = None
            try:
                profile_acquired, profile_reason, profile, url = (
                    limiter.reserve_profile_for_stream_with_url(stream or {})
                )
                if not profile_acquired:
                    details["provider_limit_reason"] = profile_reason
                    limiter.release(account_id)
                    return {
                        "acquired": False,
                        "reason": profile_reason or "provider_capacity",
                        "details": details,
                    }

                if not isinstance(url, str) or not url:
                    limiter.release_profile(profile)
                    limiter.release(account_id)
                    return {
                        "acquired": False,
                        "reason": "profile_url_incompatible",
                        "details": details,
                    }
                if profile:
                    details["profile_url_transformed"] = (
                        url != self._stream_url(stream)
                    )
                if profile:
                    details["m3u_profile_ref"] = _ref("m3u_profile", profile.get("id"))
                details["provider_slot_acquired"] = True
                preemption_token = object()
                preemption_state = {"viewer_preempted": False}

                def provider_preempt_check() -> bool:
                    if preemption_state["viewer_preempted"]:
                        return True
                    should_preempt_profile = getattr(
                        limiter,
                        "should_preempt_profile_for_viewer",
                        None,
                    )
                    if not callable(should_preempt_profile):
                        return False
                    try:
                        should_preempt = bool(should_preempt_profile(
                            profile,
                            account_id=account_id,
                            reservation_token=preemption_token,
                        ))
                    except Exception as exc:
                        logger.warning(
                            "Shadow provider viewer-preemption poll failed (%s)",
                            type(exc).__name__,
                        )
                        return False
                    if should_preempt:
                        preemption_state["viewer_preempted"] = True
                    return should_preempt

                return {
                    "acquired": True,
                    "reason": "acquired",
                    "limiter": limiter,
                    "account_id": account_id,
                    "profile": profile,
                    "url": url,
                    "preemption_token": preemption_token,
                    "preemption_state": preemption_state,
                    "provider_preempt_check": provider_preempt_check,
                    "details": details,
                }
            except Exception:
                if profile_acquired and profile is not None:
                    limiter.release_profile(profile)
                limiter.release(account_id)
                raise
        except Exception as exc:
            logger.warning(
                "Shadow next-stream pre-probe provider limit check failed (%s)",
                type(exc).__name__,
            )
            details["provider_limit_reason"] = type(exc).__name__
            return {
                "acquired": False,
                "reason": "provider_limit_unavailable",
                "details": details,
            }

    @staticmethod
    def _release_pre_probe_provider_slot(slot: Dict[str, Any]) -> None:
        limiter = slot.get("limiter")
        if limiter is None:
            return
        try:
            try:
                limiter.release_profile(slot.get("profile"))
            finally:
                limiter.release(slot.get("account_id"))
        finally:
            release_claim = getattr(limiter, "release_viewer_preemption_claim", None)
            if callable(release_claim):
                release_claim(slot.get("preemption_token"))

    @staticmethod
    def _pre_probe_slot_scope(reason: Any) -> str:
        reason_text = str(reason or "")
        if reason_text in {"checking_capacity"}:
            return "profile"
        return "provider"

    @classmethod
    def _pre_probe_slot_metric(cls, reason: Any) -> str:
        if cls._pre_probe_slot_scope(reason) == "profile":
            return "preprobe_skipped_profile_limit"
        return "preprobe_skipped_provider_limit"

    def _record_pre_probe_metric(
        self,
        metric: str,
        target: Dict[str, Any],
        details: Optional[Dict[str, Any]],
    ) -> None:
        if metric not in PRE_PROBE_METRICS:
            return
        if isinstance(details, dict):
            details["pre_probe_metric"] = metric
        payload = dict(details or {})
        payload["metric"] = metric
        summary = {
            "timestamp": self.clock(),
            "metric": metric,
            "channel_ref": target.get("channel_ref"),
            "origin_stream_ref": target.get("stream_ref"),
            "target_stream_ref": payload.get("target_stream_ref"),
            "result": payload.get("result"),
            "rejection_reason": payload.get("rejection_reason"),
            "slot_scope": payload.get("slot_scope"),
            "elapsed_ms": payload.get("elapsed_ms"),
            "provider_limited": payload.get("provider_limited"),
            "provider_slot_acquired": payload.get("provider_slot_acquired"),
            "trigger_reason": payload.get("trigger_reason") or payload.get("reason"),
        }
        summary = {key: value for key, value in summary.items() if value is not None}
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
            self._pre_probe_metrics[metric] += 1
            self._last_pre_probe = summary

    def _run_next_stream_pre_probe(
        self,
        url: str,
        config: Dict[str, Any],
        *,
        reason: str = "",
    ) -> Dict[str, Any]:
        pre_probe_config = dict(config)
        pre_probe_config["probe_duration_seconds"] = self._effective_pre_probe_duration_seconds(config)
        pre_probe_config["watcher_api_key"] = ""
        if str(reason or "") != "loop":
            pre_probe_config["loop_detection_enabled"] = False
        result = self._run_blank_probe(url, pre_probe_config)
        if self._probe_cancelled(pre_probe_config):
            if self._provider_viewer_preempted(pre_probe_config):
                return {"stopped": True, "viewer_preempted": True}
            return {"stopped": True}
        if self._pre_probe_rejection_reason(result):
            return result
        result.update(self._run_loop_probe_if_enabled(url, {"channel_ref": "pre_probe"}, pre_probe_config))
        if self._provider_viewer_preempted(pre_probe_config):
            return {"stopped": True, "viewer_preempted": True}
        return result

    @staticmethod
    def _effective_pre_probe_duration_seconds(config: Dict[str, Any]) -> int:
        configured = int(config.get("next_stream_pre_probe_duration_seconds", 8))
        minimums = [int(float(config.get("blank_min_duration_seconds", 2.0))) + 2]
        if config.get("freeze_detection_enabled"):
            minimums.append(int(float(config.get("freeze_min_duration_seconds", 5.0))) + 2)
        if config.get("no_decodable_frames_detection_enabled"):
            minimums.append(int(float(config.get("no_decodable_frames_min_duration_seconds", 10.0))) + 2)
        if config.get("silent_audio_detection_enabled"):
            minimums.append(int(float(config.get("silent_audio_min_duration_seconds", 10.0))) + 2)
        if config.get("offline_image_detection_enabled"):
            minimums.append(int(config.get("offline_image_capture_offset_seconds", 3)) + 2)
        return min(120, max(configured, *minimums))

    @staticmethod
    def _pre_probe_rejection_reason(result: Dict[str, Any]) -> Optional[str]:
        if result.get("viewer_preempted"):
            return "viewer_preempted"
        if result.get("stopped"):
            return "cancelled"
        if result.get("timeout"):
            return "timeout"
        for reason in (
            "blank",
            "offline_image",
            "solid_color",
            "freeze",
            "no_decodable_frames",
            "garbled_audio",
            "silent_audio",
            "loop",
        ):
            if result.get(f"{reason}_detected"):
                return reason
        if result.get("probe_incomplete"):
            return "incomplete_probe"
        return None

    @staticmethod
    def _pre_probe_fault_matches_active_fault(
        candidate_reason: Optional[str],
        active_reason: Optional[str],
    ) -> bool:
        candidate = str(candidate_reason or "")
        active = str(active_reason or "")
        if not candidate or not active:
            return False
        if candidate == active:
            return True
        return {candidate, active} == {"blank", "solid_color"}
