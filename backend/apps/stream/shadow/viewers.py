"""Resolve channel identities and distinguish real clients from our watchers."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from apps.stream.shadow.common import (
    AGGREGATE_ONLY_VIEWER_GRACE_SECONDS,
    DEFAULT_CONFIG,
    DEFAULT_WATCHER_USER_AGENT,
    PROXY_OUTPUT_FORMAT_ALIASES,
    SHADOW_WATCHER_USER_AGENT_MARKER,
    _ref,
)


class ShadowViewerMixin:
    def _remember_channel_identities(self, channels: Iterable[Dict[str, Any]]) -> None:
        for channel in channels or []:
            self._remember_channel_identity(channel)

    def _remember_channel_identity(self, channel: Optional[Dict[str, Any]]) -> Optional[int]:
        if not isinstance(channel, dict):
            return None
        channel_id = self._coerce_int((channel or {}).get("id"))
        if channel_id is None:
            return None
        channel_uuid = str(channel.get("uuid") or channel.get("channel_uuid") or "").strip()
        stream_ids = [
            stream_id
            for stream_id in (
                self._coerce_int(item.get("id") if isinstance(item, dict) else item)
                for item in (channel.get("streams") or [])
            )
            if stream_id is not None
        ]
        with self._lock:
            if channel_uuid:
                self._known_channel_ids_by_uuid[channel_uuid] = channel_id
            for stream_id in stream_ids:
                self._known_channel_ids_by_stream_id[stream_id] = channel_id
        return channel_id

    def _resolve_channel_id(
        self,
        udi: Any,
        candidate_id: Any,
        *,
        channel_uuid: Any = None,
        channel: Optional[Dict[str, Any]] = None,
        status: Optional[Dict[str, Any]] = None,
        current_stream_id: Any = None,
        included_ids: Optional[Iterable[int]] = None,
        included_uuids: Optional[Iterable[str]] = None,
        previous_target: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        channel_uuid_text = str(channel_uuid or "").strip()
        current_stream_id_int = self._coerce_int(current_stream_id)

        if isinstance(channel, dict):
            if not channel_uuid_text:
                channel_uuid_text = str(channel.get("uuid") or channel.get("channel_uuid") or "").strip()
            resolved = self._remember_channel_identity(channel)
            if resolved is not None:
                return resolved

        for value in (
            candidate_id,
            (status or {}).get("numeric_channel_id") if isinstance(status, dict) else None,
            (status or {}).get("id") if isinstance(status, dict) else None,
            (previous_target or {}).get("channel_id") if isinstance(previous_target, dict) else None,
        ):
            resolved = self._coerce_int(value)
            if resolved is not None:
                self._remember_channel_identity({
                    "id": resolved,
                    "uuid": channel_uuid_text,
                    "streams": [current_stream_id_int] if current_stream_id_int is not None else [],
                })
                return resolved

        if channel_uuid_text:
            with self._lock:
                resolved = self._known_channel_ids_by_uuid.get(channel_uuid_text)
            if resolved is not None:
                return resolved

        if current_stream_id_int is not None:
            with self._lock:
                resolved = self._known_channel_ids_by_stream_id.get(current_stream_id_int)
            if resolved is not None:
                return resolved

        resolved_channel = self._find_channel_for_identity(
            udi,
            channel_uuid=channel_uuid_text,
            stream_id=current_stream_id_int,
        )
        resolved = self._remember_channel_identity(resolved_channel)
        if resolved is not None:
            return resolved

        included_id_set = set(included_ids or [])
        included_uuid_set = {str(item) for item in (included_uuids or [])}
        if len(included_id_set) == 1 and channel_uuid_text and channel_uuid_text in included_uuid_set:
            resolved = next(iter(included_id_set))
            self._remember_channel_identity({
                "id": resolved,
                "uuid": channel_uuid_text,
                "streams": [current_stream_id_int] if current_stream_id_int is not None else [],
            })
            return resolved

        return None

    def _find_channel_for_identity(
        self,
        udi: Any,
        *,
        channel_uuid: str = "",
        stream_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        if not hasattr(udi, "get_channels"):
            return None
        try:
            channels = udi.get_channels() or []
        except Exception:
            return None
        for channel in channels:
            if not isinstance(channel, dict):
                continue
            if channel_uuid and str(channel.get("uuid") or channel.get("channel_uuid") or "") == channel_uuid:
                return channel
            if stream_id is not None and self._channel_has_stream(channel, stream_id):
                return channel
        return None

    @staticmethod
    def _channel_has_stream(channel: Dict[str, Any], stream_id: int) -> bool:
        stream_id_text = str(stream_id)
        for item in (channel or {}).get("streams") or []:
            value = item.get("id") if isinstance(item, dict) else item
            if str(value) == stream_id_text:
                return True
        return False

    @staticmethod
    def _coerce_int(value: Any) -> Optional[int]:
        try:
            return int(value) if value is not None and str(value) != "" else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _index_channels(channels: Iterable[Dict[str, Any]]) -> tuple[Dict[str, Dict[str, Any]], Dict[int, Dict[str, Any]]]:
        by_uuid: Dict[str, Dict[str, Any]] = {}
        by_id: Dict[int, Dict[str, Any]] = {}
        for channel in channels or []:
            if not isinstance(channel, dict):
                continue
            if channel.get("uuid"):
                by_uuid[str(channel["uuid"])] = channel
            if channel.get("id") is not None:
                try:
                    by_id[int(channel["id"])] = channel
                except (TypeError, ValueError):
                    pass
        return by_uuid, by_id

    @staticmethod
    def _is_status_active(status: Dict[str, Any]) -> bool:
        if not isinstance(status, dict):
            return False
        return bool(
            status.get("state") == "active"
            or status.get("active")
            or status.get("current_stream")
            or status.get("stream_id")
            or status.get("clients")
        )

    @staticmethod
    def _extract_stream_id(status: Dict[str, Any]) -> Optional[int]:
        value = status.get("stream_id") or status.get("current_stream_id")
        current = status.get("current_stream")
        if value is None and isinstance(current, dict):
            value = current.get("id") or current.get("stream_id")
        elif value is None:
            value = current
        # A malformed status must not identify an unrelated stream by
        # truncating a float or treating a boolean as ID 1.
        if type(value) is not int and not (isinstance(value, str) and value.isdecimal()):
            return None
        try:
            stream_id = int(value)
            return stream_id if stream_id > 0 else None
        except ValueError:
            return None

    @staticmethod
    def _extract_channel_id(channel: Optional[Dict[str, Any]], status: Dict[str, Any]) -> Optional[int]:
        value = (channel or {}).get("id") or status.get("numeric_channel_id") or status.get("id")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _channel_display_name(channel: Optional[Dict[str, Any]], status: Dict[str, Any]) -> Optional[str]:
        for value in (
            (channel or {}).get("name"),
            (channel or {}).get("channel_name"),
            status.get("channel_name"),
            status.get("name"),
        ):
            text = str(value or "").strip()
            if text:
                return text
        return None

    @staticmethod
    def _client_text(client: Any) -> str:
        if isinstance(client, dict):
            values = [
                client.get("user_agent"),
                client.get("client_id"),
                client.get("username"),
                client.get("user"),
                client.get("ip"),
            ]
            return " ".join(str(value) for value in values if value is not None)
        return str(client)

    @staticmethod
    def _watcher_client_marker(config: Dict[str, Any]) -> str:
        user_agent = str(config.get("watcher_user_agent") or DEFAULT_WATCHER_USER_AGENT).lower()
        marker = SHADOW_WATCHER_USER_AGENT_MARKER.lower()
        if marker in user_agent:
            return marker
        return user_agent

    @staticmethod
    def _status_clients(status: Dict[str, Any]) -> Optional[List[Any]]:
        clients = status.get("clients")
        if isinstance(clients, dict):
            return list(clients.values())
        if isinstance(clients, list):
            return clients
        return None

    @classmethod
    def _client_ref(cls, client: Any, index: int) -> str:
        if isinstance(client, dict):
            for key in ("client_id", "id", "session_id"):
                value = client.get(key)
                if value is not None and str(value).strip():
                    return f"{key}:{str(value).strip()}"
            parts = [
                str(client.get(key) or "").strip()
                for key in ("ip", "user", "username", "connected_at", "started_at", "user_agent")
                if str(client.get(key) or "").strip()
            ]
            if parts:
                return "|".join(parts)
        return f"{index}:{cls._client_text(client)}"

    def _real_client_refs(self, status: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        marker = self._watcher_client_marker(config)
        clients = self._status_clients(status)
        if not clients:
            return []
        refs: List[str] = []
        for index, client in enumerate(clients):
            text = self._client_text(client).lower()
            if marker and marker in text:
                continue
            if self._is_stale_real_client(client, config):
                continue
            refs.append(self._client_ref(client, index))
        return refs

    def _client_last_active_age_seconds(self, client: Any) -> Optional[float]:
        if not isinstance(client, dict):
            return None
        for key in ("last_active_ago", "last_activity_ago", "idle_seconds"):
            try:
                age = float(client.get(key))
            except (TypeError, ValueError):
                continue
            if age >= 0:
                return age
        for key in ("last_active", "last_activity_at"):
            try:
                timestamp = float(client.get(key))
            except (TypeError, ValueError):
                continue
            if timestamp > 0:
                return max(0.0, float(self.clock()) - timestamp)
        return None

    @staticmethod
    def _stale_real_client_threshold_seconds(config: Dict[str, Any]) -> float:
        try:
            grace = float(config.get("viewer_left_grace_seconds"))
        except (TypeError, ValueError):
            grace = float(DEFAULT_CONFIG["viewer_left_grace_seconds"])
        return max(1.0, grace)

    def _is_stale_real_client(self, client: Any, config: Dict[str, Any]) -> bool:
        age = self._client_last_active_age_seconds(client)
        if age is None:
            return False
        return age > self._stale_real_client_threshold_seconds(config)

    def _stale_real_client_absence(
        self,
        status: Dict[str, Any],
        config: Dict[str, Any],
        now: float,
    ) -> Optional[Dict[str, Any]]:
        marker = self._watcher_client_marker(config)
        clients = self._status_clients(status)
        if not clients:
            return None

        stale_ages: List[float] = []
        for client in clients:
            text = self._client_text(client).lower()
            if marker and marker in text:
                continue
            age = self._client_last_active_age_seconds(client)
            if age is None:
                return None
            if age <= self._stale_real_client_threshold_seconds(config):
                return None
            stale_ages.append(age)

        if not stale_ages:
            return None
        return {
            "since": max(0.0, float(now) - max(stale_ages)),
            "last_real_client_count": len(stale_ages),
            "reason": "stale_dispatcharr_client",
        }

    @staticmethod
    def _normalize_proxy_output_format(value: Any) -> Optional[str]:
        text = str(value or "").strip().lower()
        if not text:
            return None
        # Dispatcharr can expose resolved format keys such as fmp4:p21.
        text = text.split(":", 1)[0].strip()
        return PROXY_OUTPUT_FORMAT_ALIASES.get(text)

    def _real_viewer_output_format(self, status: Dict[str, Any], config: Dict[str, Any]) -> Optional[str]:
        marker = self._watcher_client_marker(config)
        clients = status.get("clients")
        if isinstance(clients, dict):
            clients = list(clients.values())
        if isinstance(clients, list):
            for client in clients:
                if marker and marker in self._client_text(client).lower():
                    continue
                if not isinstance(client, dict):
                    continue
                if self._is_stale_real_client(client, config):
                    continue
                for key in ("output_format", "resolved_output_format", "container", "format"):
                    normalized = self._normalize_proxy_output_format(client.get(key))
                    if normalized:
                        return normalized

        for key in ("output_format", "resolved_output_format", "container", "format"):
            normalized = self._normalize_proxy_output_format(status.get(key))
            if normalized:
                return normalized
        return None

    def _real_client_count(
        self,
        status: Dict[str, Any],
        config: Dict[str, Any],
        target: Optional[Dict[str, Any]] = None,
    ) -> int:
        marker = self._watcher_client_marker(config)
        clients = self._status_clients(status)
        if isinstance(clients, list):
            non_watcher_refs: List[str] = []
            visible_watcher_count = 0
            for index, client in enumerate(clients):
                text = self._client_text(client).lower()
                if marker and marker in text:
                    visible_watcher_count += 1
                    continue
                if self._is_stale_real_client(client, config):
                    continue
                non_watcher_refs.append(self._client_ref(client, index))

            if target is not None and visible_watcher_count <= 0:
                probe_started = target.get("active_probe_started_at")
                try:
                    probe_age = self.clock() - float(probe_started)
                except (TypeError, ValueError):
                    probe_age = 0.0
                probe_is_established = (
                    probe_started is not None
                    and probe_age >= AGGREGATE_ONLY_VIEWER_GRACE_SECONDS
                )
                baseline_refs = {
                    str(ref)
                    for ref in (target.get("real_client_refs") or [])
                    if str(ref).strip()
                }
                if probe_is_established and baseline_refs and non_watcher_refs:
                    still_real = [ref for ref in non_watcher_refs if ref in baseline_refs]
                    unseen = [ref for ref in non_watcher_refs if ref not in baseline_refs]
                    inferred_shadow_clients = 1 if unseen else 0
                    return len(still_real) + max(0, len(unseen) - inferred_shadow_clients)

            return len(non_watcher_refs)

        aggregate_count: Optional[int] = None
        for key in ("real_client_count", "client_count", "current_viewers", "viewer_count"):
            try:
                count = int(status.get(key))
            except (TypeError, ValueError):
                continue
            if count >= 0:
                aggregate_count = count
                break

        if target is None:
            if aggregate_count is not None:
                return aggregate_count
            return 1 if self._is_status_active(status) else 0

        probe_started = target.get("active_probe_started_at")
        try:
            probe_age = self.clock() - float(probe_started)
        except (TypeError, ValueError):
            probe_age = 0.0
        probe_is_established = probe_started is not None and probe_age >= AGGREGATE_ONLY_VIEWER_GRACE_SECONDS

        if aggregate_count is not None:
            if not probe_is_established:
                return aggregate_count
            # When Dispatcharr does not expose per-client details, a continuous
            # Shadow probe can be the only remaining downstream client. In that
            # ambiguous state we fail closed: one aggregate client means watcher
            # only, two or more means at least one real viewer remains.
            return max(0, aggregate_count - 1)

        if probe_is_established and self._is_status_active(status):
            return 0
        return 1 if self._is_status_active(status) else 0

    def _watcher_client_count(self, status: Dict[str, Any], config: Dict[str, Any]) -> int:
        return int(self._watcher_client_details(status, config).get("watcher_client_count") or 0)

    def _watcher_client_details(self, status: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
        marker = self._watcher_client_marker(config)
        if not marker:
            return {"watcher_client_count": 0}
        clients = self._status_clients(status)
        if not isinstance(clients, list):
            return {"watcher_client_count": 0}

        watcher_clients = [
            (index, client)
            for index, client in enumerate(clients)
            if marker in self._client_text(client).lower()
        ]
        details: Dict[str, Any] = {"watcher_client_count": len(watcher_clients)}
        if not watcher_clients:
            return details

        def _watcher_sort_key(item: tuple[int, Any]) -> tuple[int, float, int]:
            index, client = item
            connected_at: Any = None
            if isinstance(client, dict):
                connected_at = client.get("connected_at") or client.get("started_at")
            try:
                parsed = float(connected_at)
            except (TypeError, ValueError):
                return (1, float(index), index)
            return (0, parsed, index)

        index, client = sorted(watcher_clients, key=_watcher_sort_key)[0]
        raw_client_id: Any = None
        connected_at: Any = None
        if isinstance(client, dict):
            raw_client_id = client.get("client_id") or client.get("id") or client.get("session_id")
            connected_at = client.get("connected_at") or client.get("started_at")
        if raw_client_id is None:
            raw_client_id = f"{index}:{self._client_text(client)}"

        details["watcher_client_ref"] = _ref("client", raw_client_id)
        try:
            connected_at_float = float(connected_at)
        except (TypeError, ValueError):
            connected_at_float = None
        if connected_at_float is not None:
            details["watcher_connected_at"] = connected_at_float
            details["watcher_uptime_seconds"] = max(0, int(self.clock() - connected_at_float))
        return details

    @staticmethod
    def _find_status_for_target(proxy_status: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
        channel_uuid = str(target.get("channel_uuid") or "")
        if channel_uuid and channel_uuid in proxy_status:
            return proxy_status[channel_uuid] or {}

        channel_id = target.get("channel_id")
        channel_id_key = str(channel_id) if channel_id is not None else ""
        if channel_id_key and channel_id_key in proxy_status:
            return proxy_status[channel_id_key] or {}

        for status in proxy_status.values():
            if not isinstance(status, dict):
                continue
            status_uuid = str(status.get("channel_id") or status.get("channel_uuid") or "")
            if channel_uuid and status_uuid == channel_uuid:
                return status
            try:
                status_id = int(status.get("numeric_channel_id") or status.get("id"))
            except (TypeError, ValueError):
                continue
            if channel_id is not None and status_id == int(channel_id):
                return status

        return {}
