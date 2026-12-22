"""Manage persistent watcher reservations, processes and proxy sessions."""

from __future__ import annotations

import subprocess
from typing import Any, Dict, Iterable, Optional

from apps.stream.shadow.common import CONFIG_REVISION_KEY, _ref, logger


class ShadowWatcherMixin:
    def _persistent_watcher_snapshot(self, channel_uuid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            session = self._persistent_watchers.get(channel_uuid)
            if not session:
                return None
            process = session.get("process")
            if process is not None and process.poll() is not None:
                return None
            started_at = float(session.get("started_at") or self.clock())
            return {
                "persistent_watcher_state": "running",
                "persistent_watcher_started_at": started_at,
                "persistent_watcher_uptime_seconds": max(0, int(self.clock() - started_at)),
                "persistent_watcher_pid": getattr(process, "pid", None),
            }

    def _apply_persistent_watcher_snapshot(self, channel_uuid: str, target: Dict[str, Any]) -> None:
        snapshot = self._persistent_watcher_snapshot(channel_uuid)
        if not snapshot:
            return
        target.update(snapshot)
        with self._lock:
            watched = self._watched.get(channel_uuid)
            if watched is not None:
                watched.update(snapshot)

    @staticmethod
    def _blocking_watcher_count(target: Dict[str, Any], watcher_count: int) -> int:
        """Return watcher clients that should block starting another probe.

        A persistent watcher is intentionally kept open to stabilize Dispatcharr
        playback visibility. It is not an analysis probe and must not suppress
        future media checks. Any additional watcher client still blocks broad
        probing to avoid duplicate proxy probes.
        """
        count = max(0, int(watcher_count or 0))
        if target.get("persistent_watcher_state") == "running" and count > 0:
            return count - 1
        return count

    def _watcher_slot_available_locked(self, channel_uuid: str) -> bool:
        busy = self._active_probes.union(self._persistent_watchers)
        return channel_uuid in busy or len(busy) < self._config["max_concurrent_watchers"]

    def _start_persistent_watcher(
        self,
        channel_uuid: str,
        target: Dict[str, Any],
        config: Dict[str, Any],
        url: str,
    ) -> None:
        with self._config_mutation_lock:
            with self._lock:
                snapshot_revision = config.get(CONFIG_REVISION_KEY)
                snapshot_is_current = (
                    snapshot_revision is None
                    or (
                        isinstance(snapshot_revision, int)
                        and not isinstance(snapshot_revision, bool)
                        and snapshot_revision == self._config_revision
                    )
                )
                allowed, _reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    target,
                    self._config,
                )
                eligible = (
                    snapshot_is_current
                    and allowed
                    and self._persistent_watcher_expected(config)
                    and self._watcher_slot_available_locked(channel_uuid)
                    and not self._stop_event.is_set()
                )
            if not eligible:
                return
            proxy_session = self._shadow_proxy_session(url, config)
            try:
                proxy_session.__enter__()
                command = self._persistent_watcher_command(proxy_session.url, proxy_session.config)
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
            except Exception as exc:
                proxy_session.close()
                logger.warning(
                    "Shadow persistent watcher failed to start for %s (%s)",
                    target.get("channel_ref") or _ref("channel", channel_uuid),
                    type(exc).__name__,
                )
                return

            session = {
                "process": process,
                "proxy_session": proxy_session,
                "url": url,
                "stream_id": target.get("stream_id"),
                "output_format": target.get("viewer_output_format"),
                CONFIG_REVISION_KEY: config.get(CONFIG_REVISION_KEY),
                "started_at": self.clock(),
            }
            with self._lock:
                snapshot_is_current = self._config_snapshot_is_current_locked(config)
                allowed, _reason = self._target_allowed_by_config_locked(
                    channel_uuid,
                    target,
                    self._config,
                )
                if (
                    not snapshot_is_current or not allowed or self._stop_event.is_set()
                    or not self._watcher_slot_available_locked(channel_uuid)
                ):
                    registered = False
                else:
                    self._persistent_watchers[channel_uuid] = session
                    registered = True
            if not registered:
                self._terminate_persistent_watcher_session(session)
                return
        self._apply_persistent_watcher_snapshot(channel_uuid, target)

    def _stop_persistent_watcher(self, channel_uuid: str) -> None:
        with self._lock:
            session = self._persistent_watchers.pop(channel_uuid, None)
        if not session:
            return

        self._terminate_persistent_watcher_session(session)

    @staticmethod
    def _terminate_persistent_watcher_session(session: Dict[str, Any]) -> None:
        process = session.get("process")
        try:
            if process is None or process.poll() is not None:
                return
            try:
                process.terminate()
                process.wait(timeout=3)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=3)
                except Exception:
                    pass
        finally:
            proxy_session = session.pop("proxy_session", None)
            if proxy_session is not None:
                proxy_session.close()

    @staticmethod
    def _persistent_watcher_configured(config: Dict[str, Any]) -> bool:
        return (
            config.get("watch_mode") == "continuous"
            and bool(config.get("persistent_watcher_enabled"))
            and bool(str(config.get("watcher_api_key") or "").strip())
        )

    def _persistent_watcher_expected(self, config: Dict[str, Any]) -> bool:
        return self._persistent_watcher_configured(config) and self._uses_default_blank_probe

    def _sync_persistent_watchers(self, targets: Iterable[Dict[str, Any]], config: Dict[str, Any]) -> None:
        targets_by_uuid = {
            str(target.get("channel_uuid")): target
            for target in targets
            if target.get("channel_uuid")
            and (
                int(target.get("real_client_count") or 0) > 0
                or bool(target.get("viewer_left_grace_active"))
            )
        }
        should_keep_watchers = self._persistent_watcher_expected(config)
        if not should_keep_watchers:
            targets_by_uuid = {}

        with self._lock:
            existing_uuids = list(self._persistent_watchers)

        for channel_uuid in existing_uuids:
            target = targets_by_uuid.get(channel_uuid)
            if not target:
                self._stop_persistent_watcher(channel_uuid)
                continue
            try:
                url = self._channel_proxy_url(channel_uuid, target.get("viewer_output_format"))
            except Exception:
                self._stop_persistent_watcher(channel_uuid)
                continue
            with self._lock:
                session = self._persistent_watchers.get(channel_uuid)
            process = session.get("process") if session else None
            stale = (
                not session
                or process is None
                or process.poll() is not None
                or session.get("url") != url
                or str(session.get("stream_id")) != str(target.get("stream_id"))
                or session.get(CONFIG_REVISION_KEY) != config.get(CONFIG_REVISION_KEY)
            )
            if stale:
                self._stop_persistent_watcher(channel_uuid)
                self._start_persistent_watcher(channel_uuid, target, config, url)
            else:
                self._apply_persistent_watcher_snapshot(channel_uuid, target)

        for channel_uuid, target in targets_by_uuid.items():
            with self._lock:
                exists = channel_uuid in self._persistent_watchers
            if exists:
                continue
            try:
                url = self._channel_proxy_url(channel_uuid, target.get("viewer_output_format"))
            except Exception as exc:
                logger.warning(
                    "Shadow persistent watcher could not build proxy URL for %s: %s",
                    target.get("channel_ref") or _ref("channel", channel_uuid),
                    exc,
                )
                continue
            self._start_persistent_watcher(channel_uuid, target, config, url)
