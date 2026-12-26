"""Admission and recovery for the main Dispatcharr connection.

Only headers built for this connection opt in. In particular a Watcher key,
Teamarr, OpenStream or a provider HTTP response must never pause Dispatcharr.
"""
from functools import lru_cache
import hashlib
import hmac
import os
import logging
import math
import re
import threading
import time

import requests

from apps.core.retry_after import retry_after_seconds
from apps.core.notifications import warnings_history

logger = logging.getLogger(__name__)
SETTING = "dispatcharr_access_pause"
_PROCESS_SALT = os.urandom(16)


class DispatcharrPaused(requests.RequestException):
    """The operation was declined locally, before sending any bytes."""


class DispatcharrHeaders(dict):
    """Local request metadata is kept out of the HTTP headers."""

    def __init__(self, values, *, manual=False, preview=False, generation=None):
        super().__init__(values)
        self.manual = manual
        self.preview = preview
        self.generation = gate.generation if generation is None else generation


def cache_identity(value):
    """Derive a process-local tag only at login and administrator validation."""
    return hashlib.scrypt(value.encode(), salt=_PROCESS_SALT, n=16384, r=8, p=1).hex()


def _target_id(base):
    return hashlib.sha256(base.encode()).hexdigest()


# Only the paused key needs a verifier. Do not repeat the expensive derivation
# for each suppressed background poll. Drop this entry on recovery.
@lru_cache(maxsize=1)
def _key_verifier(key, salt):
    return hashlib.scrypt(key.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


class DispatcharrGate:
    def __init__(self):
        self.lock = threading.RLock()
        self._target = None
        self._pending = False
        self._probe = threading.Lock()
        self._pause = None
        self._restored_pause = False
        _key_verifier.cache_clear()
        self._cooldowns = {}
        self.generation = 0

    def connection_changed(self, base, *, verify_key):
        with self.lock:
            self.generation += 1
            self._target = base.rstrip("/") if isinstance(base, str) else None
            self._pending = verify_key

    def _load(self):
        if self._pause is None:
            from apps.database.manager import get_db_manager
            self._pause = get_db_manager().get_system_setting(SETTING, {}) or {}
            self._restored_pause = True
            _key_verifier.cache_clear()
        return self._pause

    def _store(self, pause):
        from apps.database.manager import get_db_manager
        self._pause = pause
        self._restored_pause = False
        if not get_db_manager().set_system_setting(SETTING, pause):
            logger.error("Could not persist Dispatcharr access status")

    def _matches_pause(self, pause, key):
        return hmac.compare_digest(_key_verifier(key, pause["salt"]), pause["identity"])

    def paused(self, base):
        with self.lock:
            pause = self._load()
            return bool(pause) and pause.get("target") == _target_id((base or "").rstrip("/"))

    def retry_after(self, base):
        with self.lock:
            deadline, _ = self._cooldowns.get((base or "").rstrip("/"), (0, 0))
            return max(0, math.ceil(deadline - time.monotonic()))

    def status(self, config):
        base = (config.get_base_url() or "").rstrip("/")
        with self.lock:
            pause = self._load()
            reason = pause.get("reason") if pause.get("target") == _target_id(base) else None
            if self._restored_pause and reason in ("invalid_api_key", "admin_required"):
                warnings_history.record(reason)
                self._restored_pause = False
            return {"paused": bool(reason), "reason": reason,
                    "retry_after": self.retry_after(base)}

    def _admit(self, base, headers):
        with self.lock:
            if headers.generation != self.generation:
                raise DispatcharrPaused("Dispatcharr configuration changed")
            deadline, _ = self._cooldowns.get(base, (0, 0))
            if time.monotonic() < deadline:
                raise DispatcharrPaused("Dispatcharr is cooling down")
            if headers.preview:
                return False
            if self._target and base != self._target:
                raise DispatcharrPaused("Dispatcharr target changed")
            pause = self._load()
            if not pause or pause.get("target") != _target_id(base):
                return self._pending and bool(headers.get("X-API-Key"))
            key = headers.get("X-API-Key", "")
            if not headers.manual and self._matches_pause(pause, key):
                raise DispatcharrPaused("Dispatcharr access paused. Check Settings → Connection.")
            return True

    def reject(self, base, headers, reason):
        if not isinstance(headers, DispatcharrHeaders) or headers.preview:
            return
        with self.lock:
            if headers.generation != self.generation:
                return
            key = headers.get("X-API-Key", "")
            pause = self._load()
            target = _target_id(base)
            if (pause.get("target") == target and pause.get("reason") == reason
                    and self._matches_pause(pause, key)):
                return
            salt = os.urandom(16).hex()
            self._store({"target": target, "identity": _key_verifier(key, salt), "salt": salt, "reason": reason})
            warnings_history.record(reason)
            self.generation += 1
            logger.warning("Dispatcharr access paused (%s). Check Settings → Connection.", reason)

    def _defer(self, base, response=None, *, preview=False):
        hint = retry_after_seconds(response) if response is not None else None
        with self.lock:
            now = time.monotonic()
            deadline, count = self._cooldowns.get(base, (0, 0))
            # Several in-flight responses belong to one failed attempt.
            if deadline <= now:
                count = min(7, count + 1)
                if not preview:
                    warnings_history.record("cooldown")
            delay = hint if hint is not None else min(60, 2 ** (count - 1))
            self._cooldowns[base] = (max(deadline, now + delay), count)

    def _exchange(self, base, headers, call, *args, **kwargs):
        try:
            response = call(*args, headers=headers, **kwargs)
        except (requests.Timeout, requests.ConnectionError):
            self._defer(base, preview=headers.preview)
            raise
        status = response.status_code
        if status == 429 or status in (500, 502, 503, 504):
            # Login already has a credential-specific fallback without a server hint.
            if not (status == 429 and args[-1].endswith("/api/accounts/token/")
                    and retry_after_seconds(response) is None):
                self._defer(base, response, preview=headers.preview)
        elif status == 401 and headers.get("X-API-Key"):
            self.reject(base, headers, "invalid_api_key")
        elif 200 <= status < 300:
            with self.lock:
                if self._cooldowns.get(base, (0,))[0] <= time.monotonic():
                    self._cooldowns.pop(base, None)
        return response

    def _verify(self, base, headers):
        """One administrator probe before allowing any operation after rotation."""
        from apps.core.dispatcharr_access import DispatcharrAccessError, require_admin_user
        response = self._exchange(base, headers, requests.get,
                                  base + "/api/accounts/users/me/", timeout=5)
        if response.status_code == 403:
            self.reject(base, headers, "admin_required")
        response.raise_for_status()
        try:
            require_admin_user(response.json())
        except DispatcharrAccessError as exc:
            if exc.code == "dispatcharr_admin_required":
                self.reject(base, headers, "admin_required")
            if headers.manual:
                raise
            raise DispatcharrPaused("Administrator access could not be verified") from exc
        except ValueError as exc:
            self._defer(base)
            raise DispatcharrPaused("Invalid Dispatcharr response") from exc
        with self.lock:
            if headers.generation != self.generation:
                raise DispatcharrPaused("Dispatcharr configuration changed")
            self._pending = False
            if self._load().get("target") == _target_id(base):
                self._store({})
                _key_verifier.cache_clear()
                logger.info("Dispatcharr administrator access restored")
        return response

    def send(self, call, *args, headers=None, **kwargs):
        if not isinstance(headers, DispatcharrHeaders):
            if headers is not None:
                kwargs["headers"] = headers
            return call(*args, **kwargs)
        url = args[-1]
        # Proxy status / stream changes and REST share one access policy.
        path = url.split("?", 1)[0]
        match = re.match(r"^(.+)/(?:api|proxy)/", path)
        base = (match.group(1) if match else path).rstrip("/")
        admin = url == base + "/api/accounts/users/me/"
        if self._admit(base, headers):
            with self._probe:
                if self._admit(base, headers):
                    try:
                        verified = self._verify(base, headers)
                    except requests.RequestException as exc:
                        # The requested write never left StreamFlow. A failed
                        # preflight must not become an uncertain POST result.
                        if admin:
                            raise
                        raise DispatcharrPaused("Dispatcharr verification failed") from exc
                    if admin:
                        return verified
            self._admit(base, headers)
        response = self._exchange(base, headers, call, *args, **kwargs)
        if response.status_code == 403 and headers.get("X-API-Key") and not headers.preview:
            if admin:
                self.reject(base, headers, "admin_required")
            else:
                # A permission error on a particular resource is not a revoked key.
                try:
                    with self._probe:
                        self._admit(base, headers)
                        self._verify(base, headers)
                except requests.RequestException:
                    pass  # Preserve the actual 403 result of the operation.
        return response


gate = DispatcharrGate()
