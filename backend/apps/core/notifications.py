"""Bounded local history. No request, channel or viewer fields enter this buffer."""
import threading
import time


class WarningHistory:
    KINDS = ("invalid_api_key", "admin_required", "login_failed", "cooldown", "watcher_limit")
    QUIET_SECONDS = 300

    def __init__(self):
        self._lock = threading.Lock()
        self._latest = {}

    def record(self, kind):
        if kind not in self.KINDS:
            return
        with self._lock:
            now = time.time_ns() // 1_000_000
            last = self._latest.get(kind)
            if last and 0 <= now - last["at"] < self.QUIET_SECONDS * 1000:
                last["at"] = now
                last["count"] = min(9999, last["count"] + 1)
            else:
                self._latest[kind] = {"kind": kind, "first": now, "at": now, "count": 1}

    def snapshot(self):
        with self._lock:
            return [item.copy() for item in self._latest.values()]


warnings_history = WarningHistory()
