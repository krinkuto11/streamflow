"""Select active channels and maintain viewer departure grace windows."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from apps.core.notifications import warnings_history

from apps.stream.shadow.common import CONFIG_REVISION_KEY, _coerce_int_set, _coerce_text_set, _ref
from apps.stream.shadow.viewers import ShadowViewerMixin


class ShadowDiscoveryMixin(ShadowViewerMixin):
    def _select_watcher_targets_locked(self, targets, config, *, single_pass):
        """Allocate one slot per channel across continuous probes and persistent watchers."""
        limit = config["max_concurrent_watchers"]
        candidates = {t["channel_uuid"]: t for t in targets}
        busy = self._active_probes.union(self._persistent_watchers)
        # A probe from a previous scan may still be shutting down. Manual
        # scans never retire persistent sessions, even outside the scan scope.
        pinned = busy if single_pass else self._active_probes
        reserved = pinned - candidates.keys()
        available = max(0, limit - len(reserved))

        # A running probe occupies its slot through viewer grace. For free
        # slots prefer real viewers and avoid restarting a healthy watcher.
        ordered = sorted(candidates.values(), key=lambda t: (
            t["channel_uuid"] not in pinned,
            not t.get("real_client_count"),
            t["channel_uuid"] not in busy,
        ))
        self._watcher_limit_skipped = [
            {key: t.get(key) for key in ("channel_id", "channel_ref", "channel_name")}
            for t in ordered[available:]
            if t.get("real_client_count") and not t.get("viewer_left_grace_active")
        ]
        if self._watcher_limit_skipped:
            warnings_history.record("watcher_limit")
        return ordered[:available]

    def discover_active_targets(
        self,
        udi: Any,
        config: Dict[str, Any],
        *,
        include_channel_ids: Any = None,
        include_channel_uuids: Any = None,
        apply_watcher_limit: bool = False,
        single_pass: bool = False,
    ) -> List[Dict[str, Any]]:
        proxy_status = udi.get_proxy_status() or {}
        channels = udi.get_channels() if hasattr(udi, "get_channels") else []
        by_uuid, by_id = self._index_channels(channels)
        self._remember_channel_identities(channels)
        excluded_ids = {int(item) for item in config.get("excluded_channel_ids", [])}
        excluded_uuids = {str(item) for item in config.get("excluded_channel_uuids", [])}
        included_ids = _coerce_int_set(include_channel_ids)
        included_uuids = _coerce_text_set(include_channel_uuids)
        if not (included_ids or included_uuids):
            included_ids = _coerce_int_set(config.get("included_channel_ids"))
            included_uuids = _coerce_text_set(config.get("included_channel_uuids"))
        if len(included_ids) == 1 and len(included_uuids) == 1:
            self._remember_channel_identity({
                "id": next(iter(included_ids)),
                "uuid": next(iter(included_uuids)),
            })
        limit_to_included = bool(included_ids or included_uuids)

        targets: List[Dict[str, Any]] = []
        watched: Dict[str, Dict[str, Any]] = {}
        excluded_active_targets: List[Dict[str, Any]] = []
        continuity_events: List[tuple[str, Dict[str, Any], Dict[str, Any]]] = []
        continuous_mode = config.get("watch_mode") == "continuous"
        persistent_watcher_expected = self._persistent_watcher_configured(config)
        viewer_left_grace_seconds = int(config.get("viewer_left_grace_seconds") or 0)
        now = self.clock()
        with self._lock:
            previous_watched = {
                channel_uuid: dict(target)
                for channel_uuid, target in self._watched.items()
            }
            previous_absences = {
                channel_uuid: dict(absence)
                for channel_uuid, absence in self._watcher_absences.items()
            }
            previous_viewer_absences = {
                channel_uuid: dict(absence)
                for channel_uuid, absence in self._viewer_absences.items()
            }
            active_probe_channels = set(self._active_probes)
        next_absences: Dict[str, Dict[str, Any]] = {}
        next_viewer_absences: Dict[str, Dict[str, Any]] = {}
        seen_active_channel_uuids = set()

        for key, raw_status in proxy_status.items():
            if not self._is_status_active(raw_status):
                continue

            channel_uuid = str(raw_status.get("channel_id") or raw_status.get("channel_uuid") or key)
            channel = by_uuid.get(channel_uuid)
            if channel is None and str(key).isdigit():
                channel = by_id.get(int(key))
                channel_uuid = str(channel.get("uuid") or key) if channel else channel_uuid
            if not channel and channel_uuid in by_uuid:
                channel = by_uuid[channel_uuid]
            seen_active_channel_uuids.add(channel_uuid)

            watcher_details = self._watcher_client_details(raw_status, config)
            watcher_clients = int(watcher_details.get("watcher_client_count") or 0)
            viewer_output_format = self._real_viewer_output_format(raw_status, config)

            stream_id = self._extract_stream_id(raw_status)
            previous_target = previous_watched.get(channel_uuid) or {}
            count_target = (
                previous_target
                if continuous_mode
                and previous_target.get("probe_state") in {"probing", "settling"}
                and previous_target.get("active_probe_started_at") is not None
                else None
            )
            real_clients = self._real_client_count(raw_status, config, count_target)
            if real_clients <= 0:
                previous_absence = previous_viewer_absences.get(channel_uuid)
                if previous_absence is None:
                    previous_absence = self._stale_real_client_absence(raw_status, config, now)
                grace_target = self._viewer_left_grace_target(
                    raw_status,
                    previous_target,
                    previous_absence,
                    watcher_details,
                    now=now,
                    grace_seconds=viewer_left_grace_seconds,
                    stream_id=stream_id,
                    watcher_clients=watcher_clients,
                    viewer_output_format=viewer_output_format,
                ) if continuous_mode else None
                if grace_target:
                    if self._is_low_impact_probe_client_settling(
                        channel_uuid,
                        grace_target,
                        raw_status,
                        config,
                        watcher_clients,
                    ):
                        self._mark_shadow_probe_client_settling(grace_target, watcher_clients)
                    absence = {
                        "since": grace_target["viewer_absent_since"],
                        "last_real_client_count": previous_target.get("real_client_count") if previous_target else None,
                    }
                    next_viewer_absences[channel_uuid] = absence
                    targets.append(grace_target)
                    watched[channel_uuid] = dict(grace_target)
                elif continuous_mode and previous_target:
                    grace_since = (
                        float(previous_absence.get("since"))
                        if previous_absence and previous_absence.get("since") is not None
                        else now
                    )
                    event_target = dict(previous_target)
                    if stream_id is not None:
                        event_target["stream_id"] = stream_id
                        event_target["stream_ref"] = _ref("stream", stream_id)
                    event_target["real_client_count"] = 0
                    event_target["watcher_client_count"] = watcher_clients
                    event_target.update(watcher_details)
                    if self._mark_viewer_left_finalized(channel_uuid, event_target):
                        continuity_events.append((
                            "viewer_left",
                            event_target,
                            {
                                "reason": "viewer_left_grace_expired" if previous_absence else "viewer_left",
                                "viewer_absent_seconds": max(0, int(now - grace_since)),
                                "viewer_left_grace_seconds": viewer_left_grace_seconds,
                            },
                        ))
                continue
            self._clear_viewer_left_finalized(channel_uuid)
            numeric_id = self._resolve_channel_id(
                udi,
                self._extract_channel_id(channel, raw_status),
                channel_uuid=channel_uuid,
                channel=channel,
                status=raw_status,
                current_stream_id=stream_id,
                included_ids=included_ids,
                included_uuids=included_uuids,
                previous_target=previous_watched.get(channel_uuid),
            )
            current_program = self._current_epg_program(channel, raw_status, numeric_id)
            not_included = (
                limit_to_included
                and numeric_id not in included_ids
                and channel_uuid not in included_uuids
            )
            explicitly_excluded = numeric_id in excluded_ids or channel_uuid in excluded_uuids
            if not_included or explicitly_excluded:
                excluded_target = {
                    "channel_uuid": channel_uuid,
                    "channel_id": numeric_id,
                    "channel_ref": _ref("channel", numeric_id or channel_uuid),
                    "channel_name": self._channel_display_name(channel, raw_status),
                    "stream_id": stream_id,
                    "stream_ref": _ref("stream", stream_id),
                    "real_client_count": real_clients,
                    "watcher_client_count": watcher_clients,
                    "state": raw_status.get("state") or "active",
                    "exclude_reason": (
                        "channel_excluded" if explicitly_excluded else "channel_not_included"
                    ),
                }
                if viewer_output_format:
                    excluded_target["viewer_output_format"] = viewer_output_format
                if current_program:
                    excluded_target["current_program"] = current_program
                excluded_active_targets.append(excluded_target)
                continue
            target = {
                "channel_uuid": channel_uuid,
                "channel_id": numeric_id,
                "channel_ref": _ref("channel", numeric_id or channel_uuid),
                "channel_name": self._channel_display_name(channel, raw_status),
                "stream_id": stream_id,
                "stream_ref": _ref("stream", stream_id),
                "real_client_count": real_clients,
                "watcher_client_count": watcher_clients,
                "state": raw_status.get("state") or "active",
                "cooldown_seconds": self._cooldown_remaining(channel_uuid),
            }
            if viewer_output_format:
                target["viewer_output_format"] = viewer_output_format
            if current_program:
                target["current_program"] = current_program
            target.update(watcher_details)
            if continuous_mode:
                probe_running = channel_uuid in active_probe_channels
                for probe_status_key in (
                    "probe_state",
                    "probe_active",
                    "active_probe_started_at",
                    "next_probe_at",
                    "last_probe",
                    "last_event",
                ):
                    if probe_status_key in previous_target:
                        target[probe_status_key] = previous_target[probe_status_key]
                previous_probe_started = previous_target.get("active_probe_started_at")
                if previous_probe_started is not None and previous_target.get("real_client_refs"):
                    target["real_client_refs"] = list(previous_target.get("real_client_refs") or [])
                else:
                    target["real_client_refs"] = self._real_client_refs(raw_status, config)
                if previous_probe_started is not None:
                    probe_target = dict(target)
                    probe_target["active_probe_started_at"] = previous_probe_started
                    target["active_probe_started_at"] = previous_probe_started
                    if self._is_low_impact_probe_client_settling(
                        channel_uuid,
                        probe_target,
                        raw_status,
                        config,
                        watcher_clients,
                    ):
                        self._mark_shadow_probe_client_settling(target, watcher_clients)
                        watcher_clients = 0
                previous_absence = previous_absences.get(channel_uuid)
                previous_watcher_count = int(previous_target.get("watcher_client_count") or 0)
                previous_watcher_ref = previous_target.get("watcher_client_ref")
                watcher_ref = target.get("watcher_client_ref")
                previous_stream_id = previous_target.get("stream_id")
                if (
                    previous_stream_id is not None
                    and stream_id is not None
                    and str(previous_stream_id) != str(stream_id)
                ):
                    expected_shadow_switch = self._switch_attempt_matches(
                        channel_uuid,
                        previous_stream_id,
                        stream_id,
                    )
                    expected_shadow_switch = (
                        expected_shadow_switch
                        or self._recent_switch_attempt_transition(
                            channel_uuid,
                            previous_stream_id,
                            stream_id,
                        )
                    )
                    if expected_shadow_switch:
                        self._reset_blank_count(channel_uuid)
                    else:
                        self._reset_detection_state(channel_uuid)
                        self._clear_cooldown(channel_uuid)
                        continuity_events.append((
                            "external_stream_change",
                            {
                                **dict(target),
                                "stream_id": previous_stream_id,
                                "stream_ref": _ref("stream", previous_stream_id),
                            },
                            {
                                "target_stream_ref": _ref("stream", stream_id),
                                "observed_stream_ref": _ref("stream", stream_id),
                                "switch_source": "external",
                                "switch_actor": "unknown",
                                "switch_actor_note": (
                                    "Dispatcharr proxy status does not expose who changed "
                                    "the active stream."
                                ),
                                "stream_change_source": "dispatcharr_proxy_status",
                                "operator_note": (
                                    "Active stream changed outside the Shadow Monitor switch path. "
                                    "Dispatcharr did not provide actor details."
                                ),
                            },
                        ))
                if watcher_clients > 0:
                    target["watcher_state"] = "watching"
                    if probe_running:
                        next_absences.pop(channel_uuid, None)
                    elif persistent_watcher_expected and previous_absence:
                        since = float(previous_absence.get("since") or now)
                        recovered_after = max(0, int(now - since))
                        target["watcher_recovered_after_seconds"] = recovered_after
                        continuity_events.append((
                            "watcher_recovered",
                            dict(target),
                            {
                                "downtime_seconds": recovered_after,
                                "last_watcher_client_ref": previous_absence.get("last_watcher_client_ref"),
                                "watcher_client_ref": target.get("watcher_client_ref"),
                            },
                        ))
                    elif (
                        persistent_watcher_expected
                        and
                        previous_watcher_count > 0
                        and previous_watcher_ref
                        and watcher_ref
                        and watcher_ref != previous_watcher_ref
                    ):
                        target["watcher_recovered_after_seconds"] = 0
                        continuity_events.append((
                            "watcher_recovered",
                            dict(target),
                            {
                                "downtime_seconds": 0,
                                "last_watcher_client_ref": previous_watcher_ref,
                                "watcher_client_ref": watcher_ref,
                            },
                        ))
                elif persistent_watcher_expected and (previous_watcher_count > 0 or previous_absence):
                    absence = previous_absence or {
                        "since": now,
                        "last_watcher_client_ref": previous_target.get("watcher_client_ref"),
                    }
                    since = float(absence.get("since") or now)
                    target["watcher_state"] = "reconnecting"
                    target["watcher_absent_since"] = since
                    target["watcher_absent_seconds"] = max(0, int(now - since))
                    if absence.get("last_watcher_client_ref"):
                        target["last_watcher_client_ref"] = absence.get("last_watcher_client_ref")
                    next_absences[channel_uuid] = dict(absence)
                    if not previous_absence:
                        continuity_events.append((
                            "watcher_reconnecting",
                            dict(target),
                            {
                                "last_watcher_client_ref": absence.get("last_watcher_client_ref"),
                                "watcher_absent_seconds": target["watcher_absent_seconds"],
                            },
                        ))
                else:
                    target["watcher_state"] = "waiting"
            targets.append(target)
            watched[channel_uuid] = dict(target)

        if continuous_mode:
            for channel_uuid, previous_target in previous_watched.items():
                if channel_uuid in watched or channel_uuid in seen_active_channel_uuids:
                    continue
                if limit_to_included:
                    previous_id = previous_target.get("channel_id")
                    if previous_id not in included_ids and channel_uuid not in included_uuids:
                        continue
                previous_absence = previous_viewer_absences.get(channel_uuid)
                grace_target = self._viewer_left_grace_target(
                    {},
                    previous_target,
                    previous_absence,
                    {},
                    now=now,
                    grace_seconds=viewer_left_grace_seconds,
                    stream_id=previous_target.get("stream_id"),
                    watcher_clients=0,
                    viewer_output_format=previous_target.get("viewer_output_format"),
                )
                if grace_target:
                    absence = {
                        "since": grace_target["viewer_absent_since"],
                        "last_real_client_count": previous_target.get("real_client_count"),
                    }
                    grace_target["proxy_status_gap"] = True
                    grace_target["watcher_state"] = (
                        "reconnecting" if persistent_watcher_expected else "waiting"
                    )
                    grace_target["last_watcher_client_count"] = previous_target.get("watcher_client_count")
                    next_viewer_absences[channel_uuid] = absence
                    targets.append(grace_target)
                    watched[channel_uuid] = dict(grace_target)
                elif previous_target:
                    grace_since = (
                        float(previous_absence.get("since"))
                        if previous_absence and previous_absence.get("since") is not None
                        else now
                    )
                    event_target = dict(previous_target)
                    event_target["real_client_count"] = 0
                    event_target["watcher_client_count"] = 0
                    event_target["proxy_status_gap"] = True
                    if self._mark_viewer_left_finalized(channel_uuid, event_target):
                        continuity_events.append((
                            "viewer_left",
                            event_target,
                            {
                                "reason": (
                                    "proxy_status_gap_grace_expired"
                                    if previous_absence else "proxy_status_gap"
                                ),
                                "viewer_absent_seconds": max(0, int(now - grace_since)),
                                "viewer_left_grace_seconds": viewer_left_grace_seconds,
                            },
                        ))

        scope_status_candidates: Dict[str, Dict[str, Any]] = {}
        for candidate in [*targets, *excluded_active_targets]:
            channel_uuid = str(candidate.get("channel_uuid") or "")
            if channel_uuid and int(candidate.get("real_client_count") or 0) > 0:
                scope_status_candidates[channel_uuid] = dict(candidate)

        with self._lock:
            # Internal run snapshots carry a revision and must be revalidated
            # against the latest persisted scope before publishing discovery
            # state.  Revisionless direct callers intentionally supply their
            # own authoritative normalized config (used by integrations and
            # focused discovery tests), so preserve that compatibility.
            scope_config = self._config if CONFIG_REVISION_KEY in config else config
            current_excluded_active_targets: List[Dict[str, Any]] = []
            for channel_uuid, candidate in scope_status_candidates.items():
                allowed, reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    candidate,
                    scope_config,
                )
                if not allowed:
                    excluded_candidate = dict(candidate)
                    excluded_candidate["exclude_reason"] = reason
                    current_excluded_active_targets.append(excluded_candidate)
            targets = [
                target
                for target in targets
                if self._target_allowed_by_config_locked(
                    str(target.get("channel_uuid") or ""),
                    target,
                    scope_config,
                )[0]
            ]
            if apply_watcher_limit:
                if not self._config_snapshot_is_current_locked(config) or self._stop_event.is_set():
                    return []
                targets = self._select_watcher_targets_locked(
                    targets, config, single_pass=single_pass,
                )
            else:
                # Direct discovery callers request the complete eligible set.
                self._watcher_limit_skipped = []
            watched = {target["channel_uuid"]: dict(target) for target in targets}
            next_absences = {
                channel_uuid: absence
                for channel_uuid, absence in next_absences.items()
                if channel_uuid in watched
            }
            next_viewer_absences = {
                channel_uuid: absence
                for channel_uuid, absence in next_viewer_absences.items()
                if channel_uuid in watched
            }
            self._watched = watched
            self._last_excluded_active_targets = current_excluded_active_targets
            self._watcher_absences = next_absences if continuous_mode else {}
            self._viewer_absences = next_viewer_absences if continuous_mode else {}
        for event_type, event_target, details in continuity_events:
            self._record_event(event_type, event_target, details)
        return targets

    def _viewer_left_grace_target(
        self,
        raw_status: Dict[str, Any],
        previous_target: Optional[Dict[str, Any]],
        previous_absence: Optional[Dict[str, Any]],
        watcher_details: Dict[str, Any],
        *,
        now: float,
        grace_seconds: int,
        stream_id: Optional[int],
        watcher_clients: int,
        viewer_output_format: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        if grace_seconds <= 0 or not previous_target:
            return None
        if previous_absence:
            since = float(previous_absence.get("since") or now)
        elif int(previous_target.get("real_client_count") or 0) > 0:
            since = now
        else:
            return None
        elapsed = max(0, int(now - since))
        if elapsed > grace_seconds:
            return None

        target = dict(previous_target)
        if stream_id is not None:
            target["stream_id"] = stream_id
            target["stream_ref"] = _ref("stream", stream_id)
        target["real_client_count"] = 0
        target["watcher_client_count"] = watcher_clients
        target["state"] = raw_status.get("state") or target.get("state") or "active"
        target["viewer_state"] = "left_grace"
        target["viewer_left_grace_active"] = True
        target["viewer_absent_since"] = since
        target["viewer_absent_seconds"] = elapsed
        target["viewer_left_grace_seconds"] = grace_seconds
        target["viewer_left_grace_remaining_seconds"] = max(0, grace_seconds - elapsed)
        target["skip_probe_reason"] = "viewer_left_grace"
        if viewer_output_format:
            target["viewer_output_format"] = viewer_output_format
        target.update(watcher_details)
        return target

    def _mark_viewer_left_grace(
        self,
        target: Dict[str, Any],
        config: Dict[str, Any],
        fresh_status: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        if self._probe_cancelled(config):
            return None
        if not config.get("_shadow_allow_viewer_left_grace"):
            return None
        grace_seconds = int(config.get("viewer_left_grace_seconds") or 0)
        if grace_seconds <= 0 or not target.get("channel_uuid"):
            return None

        channel_uuid = str(target.get("channel_uuid"))
        now = self.clock()
        with self._lock:
            previous_absence = dict(self._viewer_absences.get(channel_uuid) or {})
        if previous_absence:
            since = float(previous_absence.get("since") or now)
        else:
            since = now
        elapsed = max(0, int(now - since))
        if elapsed > grace_seconds:
            return None

        fresh_status = fresh_status or {}
        watcher_details = self._watcher_client_details(fresh_status, config) if fresh_status else {}
        watcher_clients = int(
            watcher_details.get("watcher_client_count")
            or target.get("watcher_client_count")
            or 0
        )
        stream_id = self._extract_stream_id(fresh_status) or target.get("stream_id")
        grace_target = dict(target)
        if stream_id is not None:
            grace_target["stream_id"] = stream_id
            grace_target["stream_ref"] = _ref("stream", stream_id)
        grace_target["real_client_count"] = 0
        grace_target["watcher_client_count"] = watcher_clients
        grace_target["viewer_state"] = "left_grace"
        grace_target["viewer_left_grace_active"] = True
        grace_target["viewer_absent_since"] = since
        grace_target["viewer_absent_seconds"] = elapsed
        grace_target["viewer_left_grace_seconds"] = grace_seconds
        grace_target["viewer_left_grace_remaining_seconds"] = max(0, grace_seconds - elapsed)
        grace_target["skip_probe_reason"] = "viewer_left_grace"
        if watcher_details:
            grace_target.update(watcher_details)
        if self._is_low_impact_probe_client_settling(
            channel_uuid,
            grace_target,
            fresh_status,
            config,
            watcher_clients,
        ):
            self._mark_shadow_probe_client_settling(grace_target, watcher_clients)

        with self._lock:
            allowed, _reason = self._target_allowed_by_config_locked(
                channel_uuid,
                grace_target,
                self._config,
            )
            if not allowed or self._probe_cancelled(config):
                return None
            self._viewer_absences[channel_uuid] = {
                "since": since,
                "last_real_client_count": target.get("real_client_count"),
            }
            self._watched[channel_uuid] = dict(grace_target)
        return grace_target

    def _handle_viewer_left_or_grace(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        config: Dict[str, Any],
        fresh_status: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if self._probe_cancelled(config):
            return False
        if self._mark_viewer_left_grace(target, config, fresh_status):
            return True

        self._reset_blank_count(channel_uuid)
        self._clear_switch_attempts(channel_uuid)
        target.pop("media_recovery_guard_observed", None)
        event_target = dict(target)
        event_target["real_client_count"] = 0
        with self._lock:
            allowed, _reason = self._target_allowed_by_config_locked(
                channel_uuid,
                target,
                self._config,
            )
            if not allowed or self._probe_cancelled(config):
                return False
            should_record = self._mark_viewer_left_finalized(channel_uuid, event_target)
            if should_record:
                self._record_event("viewer_left", event_target, {})
            self._watched.pop(channel_uuid, None)
            self._viewer_absences.pop(channel_uuid, None)
            self._watcher_absences.pop(channel_uuid, None)
        return False

    def _viewer_left_finalized_key(self, target: Dict[str, Any]) -> str:
        stream_ref = target.get("stream_ref")
        if stream_ref:
            return str(stream_ref)
        stream_id = target.get("stream_id")
        if stream_id is not None:
            return _ref("stream", stream_id)
        return ""

    def _mark_viewer_left_finalized(self, channel_uuid: str, target: Dict[str, Any]) -> bool:
        key = self._viewer_left_finalized_key(target)
        with self._lock:
            previous = self._viewer_left_finalized.get(channel_uuid)
            if previous and previous.get("key") == key:
                return False
            self._viewer_left_finalized[channel_uuid] = {
                "key": key,
                "timestamp": self.clock(),
            }
            self._viewer_absences.pop(channel_uuid, None)
            self._watcher_absences.pop(channel_uuid, None)
        return True

    def _clear_viewer_left_finalized(self, channel_uuid: str) -> None:
        with self._lock:
            self._viewer_left_finalized.pop(channel_uuid, None)
