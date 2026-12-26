"""System and frontend handler functions extracted from web_api."""

import ipaddress
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import requests
from flask import jsonify, make_response, send_file, send_from_directory
from sqlalchemy import inspect, text
from werkzeug.utils import safe_join

from apps.core.logging_config import setup_logging

logger = setup_logging(__name__)


# In-memory cache for public IP - refreshed at most once every 15 minutes.
_env_cache: Dict[str, Any] = {"public_ip": None, "country_code": None, "fetched_at": None}
_env_lock = threading.Lock()
_ENV_CACHE_TTL = 900  # seconds
REQUIRED_SCHEMA_TABLES = {
    "channels",
    "streams",
    "system_settings",
    "monitoring_sessions",
}


def _frontend_shell_response(static_folder: Path):
    response = make_response(send_file(static_folder / "index.html"))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def root_response(*, static_folder: Path):
    """Serve root frontend entrypoint with API fallback when not built."""
    try:
        return _frontend_shell_response(static_folder)
    except FileNotFoundError:
        return jsonify(
            {
                "message": "StreamFlow for Dispatcharr API",
                "version": "1.0",
                "endpoints": {
                    "health": "/api/health",
                    "docs": "/api/health",
                    "frontend": "React frontend not found. Build frontend and place in static/ directory.",
                },
            }
        )


def health_check_response():
    """Return process liveness without asserting downstream readiness."""
    return jsonify({
        "status": "healthy",
        "live": True,
        "timestamp": datetime.now().isoformat(),
    })


def readiness_check_response(
    *,
    get_engine,
    get_dispatcharr_config,
    get_udi_manager,
    get_required_services_status,
):
    """Return operational readiness for UI and deployment gates."""
    checks: Dict[str, Any] = {}

    try:
        engine = get_engine()
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        missing_tables = sorted(
            REQUIRED_SCHEMA_TABLES - set(inspect(engine).get_table_names())
        )
        checks["database"] = {
            "ready": not missing_tables,
            "schema_ready": not missing_tables,
            "missing_tables": missing_tables,
        }
    except Exception:
        checks["database"] = {
            "ready": False,
            "schema_ready": False,
            "reason": "database_unavailable",
        }

    try:
        dispatcharr_configured = bool(get_dispatcharr_config().is_configured())
        checks["dispatcharr_config"] = {
            "ready": dispatcharr_configured,
            "configured": dispatcharr_configured,
            "reason": None if dispatcharr_configured else "setup_required",
        }
    except Exception:
        checks["dispatcharr_config"] = {
            "ready": False,
            "configured": False,
            "reason": "config_unavailable",
        }

    initialization: Dict[str, Any] = {}
    try:
        udi = get_udi_manager()
        initialized = bool(udi.is_initialized())
        network_ready = bool(udi.is_network_ready())
        pending = bool(udi.is_initialization_pending())
        initialization = dict(udi.get_init_progress() or {})
        udi_status = dict(udi.get_status() or {})
        checks["udi"] = {
            "ready": initialized and network_ready,
            "initialized": initialized,
            "network_ready": network_ready,
            "initialization_pending": pending,
            "data_counts": udi_status.get("data_counts") or {},
        }
    except Exception:
        checks["udi"] = {
            "ready": False,
            "initialized": False,
            "network_ready": False,
            "initialization_pending": False,
            "reason": "udi_unavailable",
        }

    try:
        services = dict(get_required_services_status() or {})
    except Exception:
        services = {
            "runtime_services": {
                "required": True,
                "ready": False,
                "state": "status_unavailable",
            }
        }
    services_ready = all(
        not bool(details.get("required")) or bool(details.get("ready"))
        for details in services.values()
        if isinstance(details, dict)
    )
    checks["services"] = {"ready": services_ready, "items": services}

    ready = all(bool(check.get("ready")) for check in checks.values())
    initialization.setdefault("percentage", 100 if ready else 0)
    initialization.setdefault("status", "completed" if ready else "pending")
    initialization.setdefault(
        "message",
        "StreamFlow is ready" if ready else "Waiting for required startup checks",
    )
    payload = {
        "status": "ready" if ready else "not_ready",
        "ready": ready,
        "timestamp": datetime.now().isoformat(),
        "checks": checks,
        "initialization": initialization,
    }
    return jsonify(payload), 200 if ready else 503


def get_version_response(*, current_file: Path):
    """Get application version from env var or known artifact locations."""
    try:
        env_version = os.getenv("STREAMFLOW_VERSION")
        if env_version:
            return jsonify({"version": env_version})

        candidate_files = [
            current_file.parent / "version.txt",
            current_file.parents[2] / "version.txt",
            current_file.parents[2] / "static" / "version.txt",
        ]

        version = "dev-unknown"
        for version_file in candidate_files:
            if version_file.exists():
                value = version_file.read_text().strip()
                if value:
                    version = value
                    break

        return jsonify({"version": version})
    except Exception as exc:
        logger.error(f"Failed to read version: {exc}")
        return jsonify({"version": "dev-unknown"})


def _read_egress():
    # Query the container's own route. A separate Dispatcharr instance can
    # have a different exit IP. No client or provider addresses are sent.
    for url in ("https://api.country.is/", "https://api64.ipify.org?format=json"):
        try:
            response = requests.get(url, timeout=2, allow_redirects=False)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload["ip"], str) or "%" in payload["ip"]:
                continue
            ip = str(ipaddress.ip_address(payload["ip"]))
            code = str(payload.get("country", "")).upper()
            return ip, code if len(code) == 2 and code.isascii() and code.isalpha() else None
        except (requests.RequestException, ValueError, TypeError, KeyError):
            continue
    logger.warning("Public IP lookup unavailable")
    return None, None


def get_environment_response():
    """Cache one IP/country pair, including negative results, across clients."""
    with _env_lock:
        fetched = _env_cache.get("fetched_at")
        if fetched is None or time.monotonic() - fetched >= _ENV_CACHE_TTL:
            ip, code = _read_egress()
            _env_cache.update(public_ip=ip, country_code=code, fetched_at=time.monotonic())
        public_ip = _env_cache["public_ip"]
        country_code = _env_cache.get("country_code")

    # debug_mode is exposed so the frontend can conditionally render dev-only
    # tooling (e.g. the UDI fault injection panel).  It is derived purely from
    # the DEBUG_MODE env var and is always False in production containers where
    # that var is not set.
    debug_mode = os.getenv("DEBUG_MODE", "false").lower() in ("true", "1", "yes", "on")

    return jsonify(
        {
            "public_ip": public_ip,
            "country_code": country_code,
            "country_name": None,
            "debug_mode": debug_mode,
        }
    )


def serve_frontend_response(*, static_folder: Path, path: str):
    """Serve static frontend assets or fallback to index.html for SPA routes."""
    resolved_path_str = safe_join(str(static_folder), path)
    if resolved_path_str is None:
        return jsonify({"error": "Invalid path"}), 400

    resolved_path = Path(resolved_path_str)
    if resolved_path.exists() and resolved_path.is_file():
        return send_from_directory(static_folder, path)

    try:
        return _frontend_shell_response(static_folder)
    except FileNotFoundError:
        return jsonify({"error": "Frontend not found"}), 404
