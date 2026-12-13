"""Dispatcharr API handler functions extracted from web_api."""

import os
import threading
import time
from typing import Any, Callable, Dict, Optional

import requests
from flask import jsonify

from apps.core.auth import _clear_token_validation_cache
from apps.core.dispatcharr_gate import DispatcharrHeaders, DispatcharrPaused, gate
from apps.core.logging_config import setup_logging
from apps.core.dispatcharr_access import DispatcharrAccessError, probe_admin_access
from apps.background.setup_startup import initialize_setup_data

logger = setup_logging(__name__)


def get_dispatcharr_config_response(*, get_dispatcharr_config: Callable[[], Any]):
    """Get current Dispatcharr configuration without exposing password."""
    try:
        config_manager = get_dispatcharr_config()
        config = config_manager.get_config()
        return jsonify(config)
    except Exception as exc:
        logger.error(f"Error getting Dispatcharr config: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500


def _refresh_saved_connection(*, udi, base, generation, on_initialized):
    """Wait out a server deadline in the background. Only refresh the latest save."""
    for _ in range(3):
        while generation == gate.generation:
            delay = gate.retry_after(base)
            if not delay:
                break
            time.sleep(min(5, delay))
        if generation != gate.generation:
            return False
        if initialize_setup_data(udi=udi, force_refresh=True, on_initialized=on_initialized):
            return True
        if not gate.retry_after(base):
            return False
    return False


def _throttled_response(base):
    delay = gate.retry_after(base)
    response = jsonify({"success": False, "retry_after": delay,
                        "error": f"Dispatcharr is limiting requests. Retry in {delay} seconds."})
    response.headers["Retry-After"] = str(delay)
    return response, 429


def update_dispatcharr_config_response(
    *,
    payload: Optional[Dict[str, Any]],
    get_dispatcharr_config: Callable[[], Any],
    get_udi_manager: Callable[[], Any],
    on_initialized: Optional[Callable[[], Any]] = None,
):
    """Update Dispatcharr configuration and trigger UDI refresh when configured."""
    try:
        data = payload
        if not data:
            return jsonify({"error": "No configuration data provided"}), 400

        config_manager = get_dispatcharr_config()

        base_url = data.get("base_url")
        auth_mode = data.get("auth_mode")
        username = data.get("username")
        password = data.get("password") if not data.get("clear_password") else ""
        api_key = data.get("api_key") if not data.get("clear_api_key") else ""
        stream_fetch_page_size = data.get("stream_fetch_page_size")
        stream_fetch_max_workers = data.get("stream_fetch_max_workers")

        if password == "" and config_manager.get_password() and not data.get("clear_password"):
            password = None
        if api_key == "" and config_manager.get_api_key() and not data.get("clear_api_key"):
            api_key = None

        if (api_key is not None and config_manager.api_key_managed_externally() is True
                or password is not None and config_manager.password_managed_externally() is True):
            return jsonify({"error": "Update this secret in the container environment or secret file."}), 409

        # No worker may dispatch with a partially updated (URL, key) pair.
        with gate.lock:
            success = config_manager.update_config(
                base_url=base_url,
                auth_mode=auth_mode,
                username=username,
                password=password,
                api_key=api_key,
                stream_fetch_page_size=stream_fetch_page_size,
                stream_fetch_max_workers=stream_fetch_max_workers,
            )

            if not success:
                return jsonify({"error": "Failed to save configuration"}), 500

            if base_url is not None:
                os.environ["DISPATCHARR_BASE_URL"] = base_url.strip()
            if username is not None:
                os.environ["DISPATCHARR_USER"] = username.strip()
            # A UI secret in os.environ would become an external override on the next save.
            os.environ["DISPATCHARR_TOKEN"] = ""
            base = config_manager.get_base_url()
            gate.connection_changed(base, verify_key=config_manager.get_auth_mode() == "api_key")
            generation = gate.generation
            _clear_token_validation_cache()

        if config_manager.is_configured():
            try:
                logger.info("Dispatcharr credentials updated, triggering background UDI Manager initialize...")
                udi = get_udi_manager()
                threading.Thread(
                    target=_refresh_saved_connection,
                    kwargs={"udi": udi, "base": base, "generation": generation, "on_initialized": on_initialized},
                    daemon=True,
                ).start()
                logger.info("UDI Manager initialization started in background")
            except Exception as exc:
                logger.warning(
                    f"Failed to initialize UDI Manager after config update: {exc}. "
                    f"Data may not be available until manual refresh or application restart."
                )

        return jsonify({"message": "Dispatcharr configuration updated successfully"})
    except Exception as exc:
        logger.error(f"Error updating Dispatcharr config: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500


def test_dispatcharr_connection_response(
    *,
    payload: Optional[Dict[str, Any]],
    get_dispatcharr_config: Callable[[], Any],
    on_recovered: Optional[Callable[[], Any]] = None,
):
    """Test Dispatcharr connection with provided or existing credentials."""
    try:
        data = payload or {}
        config_manager = get_dispatcharr_config()

        test_base_url = data.get("base_url") or config_manager.get_base_url()
        test_auth_mode = data.get("auth_mode") or config_manager.get_auth_mode()
        test_username = data.get("username") or config_manager.get_username()
        test_password = data.get("password") or config_manager.get_password()
        test_api_key = data.get("api_key") or config_manager.get_api_key()

        if test_auth_mode == "api_key":
            if not all([test_base_url, test_api_key]):
                return (
                    jsonify(
                        {
                            "success": False,
                            "error": "Missing required credentials (base_url, api_key)",
                        }
                    ),
                    400,
                )

            try:
                saved = (test_base_url == config_manager.get_base_url()
                         and config_manager.get_auth_mode() == "api_key"
                         and test_api_key == config_manager.get_api_key())
                paused = saved and gate.status(config_manager)["paused"]
                probe_admin_access(
                    test_base_url,
                    headers=DispatcharrHeaders({
                        "Authorization": f"ApiKey {test_api_key}",
                        "X-API-Key": test_api_key,
                        "Accept": "application/json",
                    }, manual=True, preview=not saved),
                    get=requests.get,
                    timeout=10,
                )
                if paused and on_recovered and not gate.status(config_manager)["paused"]:
                    _clear_token_validation_cache()
                    on_recovered()
                return jsonify({"success": True, "message": "Connection successful"})
            except DispatcharrPaused:
                return _throttled_response(test_base_url)
            except DispatcharrAccessError as exc:
                return jsonify({"success": False, "code": exc.code, "error": str(exc)}), 403
            except requests.exceptions.Timeout:
                return (
                    jsonify(
                        {
                            "success": False,
                            "error": "Connection timeout. Please check the URL and network connectivity.",
                        }
                    ),
                    400,
                )
            except requests.exceptions.ConnectionError:
                return jsonify({"success": False, "error": "Could not connect to Dispatcharr. Please check the URL."}), 400
            except requests.exceptions.HTTPError as exc:
                if exc.response.status_code == 429:
                    return _throttled_response(test_base_url)
                if exc.response.status_code == 401:
                    return jsonify({"success": False, "error": "Invalid API key"}), 401
                return jsonify({"success": False, "error": f"HTTP error: {exc.response.status_code}"}), 400
            except Exception:
                logger.warning("Dispatcharr API key connection test failed unexpectedly", exc_info=True)
                return jsonify({"success": False, "error": "Connection failed. Please check the URL and credentials."}), 400

        if not all([test_base_url, test_username, test_password]):
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Missing required credentials (base_url, username, password)",
                    }
                ),
                400,
            )

        login_url = f"{test_base_url}/api/accounts/token/"

        try:
            resp = gate.send(
                requests.post, login_url,
                headers=DispatcharrHeaders({"Content-Type": "application/json"}, preview=True),
                json={"username": test_username, "password": test_password},
                timeout=10,
            )
            resp.raise_for_status()
            body = resp.json()
            token = body.get("access") or body.get("token")

            if token:
                probe_admin_access(
                    test_base_url,
                    headers=DispatcharrHeaders({"Authorization": f"Bearer {token}", "Accept": "application/json"},
                                               preview=True),
                    get=requests.get,
                    timeout=10,
                )
                return jsonify({"success": True, "message": "Connection successful"})

            return jsonify({"success": False, "error": "No token received from Dispatcharr"}), 400
        except DispatcharrPaused:
            return _throttled_response(test_base_url)
        except DispatcharrAccessError as exc:
            return jsonify({"success": False, "code": exc.code, "error": str(exc)}), 403
        except requests.exceptions.Timeout:
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Connection timeout. Please check the URL and network connectivity.",
                    }
                ),
                400,
            )
        except requests.exceptions.ConnectionError:
            return jsonify({"success": False, "error": "Could not connect to Dispatcharr. Please check the URL."}), 400
        except requests.exceptions.HTTPError as exc:
            if exc.response.status_code == 429:
                return _throttled_response(test_base_url)
            if exc.response.status_code == 401:
                return jsonify({"success": False, "error": "Invalid username or password"}), 401
            return jsonify({"success": False, "error": f"HTTP error: {exc.response.status_code}"}), 400
        except Exception:
            logger.warning("Dispatcharr credential connection test failed unexpectedly", exc_info=True)
            return jsonify({"success": False, "error": "Connection failed. Please check the URL and credentials."}), 400
    except Exception as exc:
        logger.error(f"Error testing Dispatcharr connection: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500


def get_udi_initialization_status_response(*, get_udi_manager: Callable[[], Any]):
    """Get current UDI initialization progress."""
    try:
        udi = get_udi_manager()
        progress = udi.get_init_progress()
        return jsonify(progress)
    except Exception as exc:
        logger.error(f"Error getting UDI initialization status: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500


def initialize_udi_response(*, get_dispatcharr_config: Callable[[], Any], get_udi_manager: Callable[[], Any]):
    """Initialize UDI manager with Dispatcharr credentials and return counts."""
    try:
        config_manager = get_dispatcharr_config()

        if not config_manager.is_configured():
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Dispatcharr is not fully configured. Please provide a base URL and a valid authentication method.",
                    }
                ),
                400,
            )

        logger.info("Initializing UDI Manager with fresh data from Dispatcharr...")
        udi = get_udi_manager()

        success = udi.initialize(force_refresh=True)

        if success:
            channels = udi.get_channels()
            streams = udi.get_streams()
            m3u_accounts = udi.get_m3u_accounts()

            logger.info(
                f"UDI Manager initialized successfully: {len(channels)} channels, {len(streams)} streams, {len(m3u_accounts)} M3U accounts"
            )

            return jsonify(
                {
                    "success": True,
                    "message": "UDI Manager initialized successfully",
                    "data": {
                        "channels_count": len(channels),
                        "streams_count": len(streams),
                        "m3u_accounts_count": len(m3u_accounts),
                    },
                }
            )

        logger.error("Failed to initialize UDI Manager")
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Failed to initialize UDI Manager. Please check the logs for details.",
                }
            ),
            500,
        )

    except Exception as exc:
        logger.error(f"Error initializing UDI Manager: {exc}", exc_info=True)
        return jsonify({"success": False, "error": "Failed to initialize UDI Manager. Please check the server log for details."}), 500
