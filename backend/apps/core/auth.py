"""
Canonical Dispatcharr authentication module.

Provides token management, login, and auth-header construction used by both
the UDI fetcher (apps.udi.fetcher) and the API utility layer (apps.core.api_utils).

Neither module should define its own copies of these functions — import from here.
This module must NOT import from apps.udi or apps.core.api_utils to avoid circular
imports (fetcher ← manager ← api_utils, both of which depend on auth).
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import requests
from dotenv import load_dotenv, set_key

from apps.config.dispatcharr_config import get_dispatcharr_config
from apps.core.logging_config import setup_logging, log_api_request, log_api_response
from apps.core.dispatcharr_gate import DispatcharrHeaders, DispatcharrPaused, cache_identity, gate
from apps.core.notifications import warnings_history
from apps.core.retry_after import retry_after_seconds
from apps.core.dispatcharr_access import DispatcharrAccessError, probe_admin_access

logger = setup_logging(__name__)

env_path = Path(".") / ".env"

if env_path.exists():
    load_dotenv(dotenv_path=env_path)

# ---------------------------------------------------------------------------
# Shared state — single instances shared by all importers
# ---------------------------------------------------------------------------

_token_validation_cache: Dict[str, float] = {}
TOKEN_VALIDATION_TTL = int(os.getenv("TOKEN_VALIDATION_TTL", "60"))

# Serialises concurrent token-refresh calls so a burst of 401 responses
# only triggers one login() and one .env write.
_token_refresh_lock = threading.RLock()
_login_retry_key: Optional[str] = None
_login_retry_deadline = 0.0
_login_generation = 0
LOGIN_RETRY_BACKOFF_SECONDS = 2.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_base_url() -> Optional[str]:
    config = get_dispatcharr_config()
    return config.get_base_url()


def _validate_token(token: str) -> bool:
    """Return True if token is accepted by Dispatcharr, using a TTL cache."""
    if not token:
        return False
    return _validate_auth_headers(
        DispatcharrHeaders({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }),
        cache_key=f"bearer:{token}",
    )


def _validate_auth_headers(headers: Dict[str, str], cache_key: Optional[str] = None, *, fresh=False) -> bool:
    """Return True if Dispatcharr accepts the provided auth headers."""
    base_url = _get_base_url()
    if not base_url or not headers:
        return False

    cache_key = cache_key or headers.get("Authorization") or headers.get("X-API-Key") or ""
    if not cache_key:
        return False

    cache_key = cache_identity(f"{base_url}:{gate.generation}:{cache_key}")
    now = time.time()
    cached_time = _token_validation_cache.get(cache_key)
    if not fresh and cached_time is not None:
        age = now - cached_time
        if age < TOKEN_VALIDATION_TTL and not gate.paused(base_url):
            logger.debug(f"Dispatcharr auth validation cached (age: {age:.1f}s)")
            return True
        logger.debug(f"Dispatcharr auth validation cache expired (age: {age:.1f}s)")

    try:
        test_url = f"{base_url.rstrip('/')}/api/accounts/users/me/"
        log_api_request(logger, "GET", test_url)
        start = time.time()
        probe_admin_access(base_url, headers, get=requests.get, timeout=5)
        elapsed = time.time() - start
        log_api_response(logger, "GET", test_url, 200, elapsed)
        _token_validation_cache[cache_key] = start
        logger.debug(f"Dispatcharr admin auth validated and cached for {TOKEN_VALIDATION_TTL}s")
        return True
    except DispatcharrAccessError as exc:
        logger.warning("%s", exc)
        _token_validation_cache.pop(cache_key, None)
        return False
    except Exception:
        _token_validation_cache.pop(cache_key, None)
        return False


def _clear_token_validation_cache() -> None:
    _token_validation_cache.clear()
    logger.debug("Token validation cache cleared")


def _login() -> bool:
    """Serialize logins and honor a shared cooldown for these credentials."""
    global _login_retry_key, _login_retry_deadline, _login_generation
    with _token_refresh_lock:
        config = get_dispatcharr_config()
        if config.get_auth_mode() == 'api_key':
            return _login_once()
        identity = (config.get_base_url(), config.get_username(), config.get_password())
        key = cache_identity(repr(identity))
        if key != _login_retry_key:
            _login_retry_key = key
            _login_retry_deadline = 0.0
        wait = max(0.0, _login_retry_deadline - time.monotonic())
        if wait:
            logger.info('Waiting %.1f seconds before retrying throttled Dispatcharr login', wait)
            if wait > 60:
                return False
            time.sleep(wait)
        success = _login_once()
        if success:
            _login_retry_deadline = 0.0
            _login_generation += 1
        return success


def _login_once() -> bool:
    """Authenticate with Dispatcharr and persist the token.

    Returns True on success, False on any failure.
    """
    config = get_dispatcharr_config()
    if config.get_auth_mode() == "api_key":
        logger.info("Dispatcharr API key auth is configured; token login is not required.")
        return bool(config.get_api_key())

    username = config.get_username()
    password = config.get_password()
    base_url = config.get_base_url()

    if not all([username, password, base_url]):
        logger.error(
            "DISPATCHARR_USER, DISPATCHARR_PASS, and DISPATCHARR_BASE_URL must all be configured."
        )
        return False

    login_url = f"{base_url}/api/accounts/token/"
    logger.info(f"Attempting login to {base_url}...")

    try:
        log_api_request(logger, "POST", login_url, json={"username": username, "password": "***"})
        start = time.time()
        resp = gate.send(
            requests.post, login_url,
            headers=DispatcharrHeaders({"Content-Type": "application/json"}, preview=True),
            json={"username": username, "password": password},
            timeout=10,
        )
        elapsed = time.time() - start
        log_api_response(logger, "POST", login_url, resp.status_code, elapsed)
        resp.raise_for_status()

        data = resp.json()
        token = data.get("access") or data.get("token")

        if token:
            _clear_token_validation_cache()
            if env_path.exists():
                set_key(env_path, "DISPATCHARR_TOKEN", token)
                logger.info("Login successful — token saved to .env.")
            else:
                os.environ["DISPATCHARR_TOKEN"] = token
                logger.info("Login successful — token stored in memory (no .env file).")
            return True

        warnings_history.record("login_failed")
        logger.error("Login failed: no access token in response.")
        return False

    except requests.exceptions.RequestException as e:
        # Saved password login bypasses the API-key gate. Count only real attempts.
        if not isinstance(e, DispatcharrPaused):
            warnings_history.record("login_failed")
        if e.response is not None and e.response.status_code == 429:
            global _login_retry_deadline
            delay = retry_after_seconds(e.response)
            if delay is None:
                delay = LOGIN_RETRY_BACKOFF_SECONDS
            _login_retry_deadline = time.monotonic() + delay
            logger.warning('Dispatcharr login throttled; next login deferred for %.1f seconds', delay)
            return False
        if hasattr(e, "response") and e.response is not None:
            logger.error(f"Login request failed: {e} — {e.response.text}")
        else:
            logger.error(f"Login request failed: {e}")
        return False
    except json.JSONDecodeError:
        warnings_history.record("login_failed")
        logger.error("Login failed: invalid JSON response from server.")
        return False


def _get_auth_headers() -> Dict[str, str]:
    """Return Authorization headers, logging in first if no token is present.

    Raises RuntimeError if login fails or the token is missing after login.
    """
    generation = gate.generation
    config = get_dispatcharr_config()
    if config.get_auth_mode() == "api_key":
        api_key = config.get_api_key()
        if not api_key:
            raise RuntimeError("Dispatcharr API key is not configured")
        return DispatcharrHeaders({
            "Authorization": f"ApiKey {api_key}",
            "X-API-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }, generation=generation)

    current_token = os.getenv("DISPATCHARR_TOKEN")

    if current_token:
        return DispatcharrHeaders({
            "Authorization": f"Bearer {current_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }, generation=generation)

    logger.info("DISPATCHARR_TOKEN not found — attempting login...")
    with _token_refresh_lock:
        current_token = os.getenv("DISPATCHARR_TOKEN")
        if not current_token:
            if _login():
                if env_path.exists():
                    load_dotenv(dotenv_path=env_path, override=True)
                current_token = os.getenv("DISPATCHARR_TOKEN")
                if not current_token:
                    raise RuntimeError("Login succeeded but DISPATCHARR_TOKEN not found in environment")
            else:
                raise RuntimeError("Dispatcharr login failed — check DISPATCHARR_USER / DISPATCHARR_PASS")

    return DispatcharrHeaders({
        "Authorization": f"Bearer {current_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }, generation=generation)


def _refresh_token() -> bool:
    """Refresh the token, serialised so only one thread runs login() at a time."""
    observed_generation = _login_generation
    with _token_refresh_lock:
        config = get_dispatcharr_config()
        if config.get_auth_mode() == "api_key":
            logger.info("Dispatcharr API key auth is configured; token refresh is not available.")
            return False

        # A caller waiting behind a completed refresh can reuse its token.
        if _login_generation != observed_generation and os.getenv('DISPATCHARR_TOKEN'):
            return True

        logger.info("Token expired or invalid — refreshing...")
        if _login():
            if env_path.exists():
                load_dotenv(dotenv_path=env_path, override=True)
            logger.info("Token refreshed successfully.")
            return True
        logger.error("Token refresh failed.")
        return False
