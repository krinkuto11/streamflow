"""Operator diagnostics. Only closed-vocabulary summaries may enter the support report."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time

import requests
from flask import jsonify, make_response

from apps.core.api_responses import error_response
from apps.core.dispatcharr_gate import gate
from apps.database.connection import CONFIG_DIR, DB_PATH, get_engine
from apps.database.migrations import MIGRATIONS


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(key, title, status, detail, action=None, target=None):
    """Callers supply static text or strictly typed counts, never external messages."""
    return dict(id=key, title=title, status=status, detail=detail, action=action, target=target)


class DiagnosticEvents(logging.Handler):
    """Store only event metadata at the point of logging, never a message or args."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.events = deque(maxlen=25)

    def emit(self, record):
        area = next((name for name in ("automation", "api", "config", "core", "database", "stream", "udi")
                     if record.name.startswith("apps." + name + ".")), None)
        if area:
            self.events.append(dict(at=_now(), area=area,
                                    level="error" if record.levelno >= logging.ERROR else "warning"))

    def snapshot(self):
        self.acquire()
        try:
            return list(self.events)
        finally:
            self.release()


events = DiagnosticEvents()


def _storage(directory, key, title):
    try:
        # A real, disposable file tests read-only mounts and ACLs as the runtime user.
        with tempfile.TemporaryFile(dir=directory) as probe:
            probe.write(b"1")
            probe.flush()
        space = shutil.disk_usage(directory)
        low = space.free < 512 * 1024**2
        return _row(key, title, "warning" if low else "ok",
                    f"Writable · {space.free / 1024**3:.2f} GiB free of {space.total / 1024**3:.2f} GiB.",
                    "Less than 512 MiB available. Check volume usage." if low else None)
    except OSError:
        return _row(key, title, "error", "Storage is unavailable or not writable.",
                    "Check free space, volume mounts and file permissions.")


def _schema():
    try:
        with get_engine().connect() as db:
            versions = {int(r[0]) for r in db.exec_driver_sql("SELECT version FROM schema_migrations")}
        expected = {item.version for item in MIGRATIONS}
        if versions == expected:
            return _row("schema", "Database migrations", "ok", f"All {len(expected)} migrations applied.")
        return _row("schema", "Database migrations", "warning",
                    f"{len(expected - versions)} missing · {len(versions - expected)} unknown.",
                    "Check the image version and startup logs before continuing.")
    except Exception:
        return _row("schema", "Database migrations", "unknown", "Migration history unavailable.",
                    "Check the database mount and startup logs.")


def _integrity():
    """Limit both busy time and VM work. Never change the live connection."""
    try:
        db = sqlite3.connect(Path(DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            deadline = time.monotonic() + 5
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
            result = db.execute("PRAGMA quick_check(1)").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return _row("integrity", "SQLite quick check", "unknown", "Check unavailable or timed out.",
                    "Retry while idle and inspect storage and database logs.")
    if result == ("ok",):
        return _row("integrity", "SQLite quick check", "ok", "No errors reported.")
    return _row("integrity", "SQLite quick check", "error", "SQLite reported an integrity problem.",
                "Check storage and review your host backup before making changes.")


def _runtime(readiness):
    checks = make_response(readiness()).get_json()["checks"]
    for key, title, action in (
        ("database", "Database connection", "Check the database mount and required tables."),
        ("dispatcharr_config", "Dispatcharr configuration", "Review connection settings."),
        ("udi", "Dispatcharr data cache", "Check network access and initialization progress."),
        ("services", "Background services", "Check configured workers and startup logs."),
    ):
        ok = checks[key]["ready"]
        yield _row(key, title, "ok" if ok else "warning", "Ready." if ok else "Not ready.",
                   None if ok else action, "/settings#connection" if key == "dispatcharr_config" else None)


def _access(config):
    access = gate.status(config)
    if access["paused"]:
        return _row("access", "Dispatcharr access", "error", "Authentication or permission checks paused access.",
                    "Correct the administrator credentials in Connections.", "/settings#connection")
    if access["retry_after"]:
        return _row("access", "Dispatcharr access", "warning",
                    f"Connection cooling down for {int(access['retry_after'])} s.", "Wait before retrying.")
    return _row("access", "Dispatcharr access", "unknown",
                "No access block. Run extended checks to verify the API and administrator role.")


def _dispatcharr(config):
    # Reuse StreamFlow's credential guard. Never use a preview or bypass a pause.
    from apps.core.auth import _get_auth_headers, _validate_auth_headers

    access = _access(config)
    if access["status"] != "unknown" or not config.is_configured():
        return [access], False
    try:
        if config.get_auth_mode() != "api_key" and not os.getenv("DISPATCHARR_TOKEN"):
            return [_row("access", "Dispatcharr access", "unknown", "No active login session.",
                         "Test the connection first.", "/settings#connection")], False
        has_role = _validate_auth_headers(_get_auth_headers(), fresh=True)
    except Exception:
        has_role = False
    if not has_role:
        return [_row("access", "Dispatcharr API and permissions", "warning",
                     "Administrator access could not be verified.", "Review connectivity and credentials.",
                     "/settings#connection")], False
    rows = [_row("access", "Dispatcharr API and permissions", "ok",
                 "Account API reachable · administrator role verified. No update requests sent.")]
    version = None
    try:
        response = requests.get(config.get_base_url().rstrip("/") + "/api/core/version/",
                                allow_redirects=False, timeout=3)
        if response.status_code == 200:
            version = _version(response.json().get("version"))
    except (requests.RequestException, ValueError, AttributeError):
        pass
    if version:
        # Report observed capabilities, never infer support from a version string.
        rows.append(_row("compatibility", "Dispatcharr version and API", "ok",
                         f"Version {version} · version and account endpoints verified. Other operations untested."))
    else:
        rows.append(_row("compatibility", "Dispatcharr version and API", "unknown",
                         "This installation did not report a recognized version.",
                         "Check Dispatcharr’s version and the API route in the reverse proxy."))
    return rows, True


def _version(value):
    # Never echo arbitrary text, branch names, endpoint strings, or four-part IPs.
    if isinstance(value, str) and re.fullmatch(r"v?\d{1,4}\.\d{1,4}\.\d{1,4}|dev-\d{8}", value):
        return value
    return None


def _hardware(checker):
    status = checker.get_hardware_acceleration_status()
    config = status.get("config") or {}
    if "enabled" not in config:
        return _row("hardware", "Decoding", "unknown", "Hardware configuration unavailable.")
    if not config["enabled"]:
        return _row("hardware", "Decoding", "ok", "CPU decoding selected.")
    reported = status.get("mode_supported") and not status.get("error")
    return _row("hardware", "Decoding", "ok" if reported else "warning",
                "Hardware method reported." if reported else "Configured hardware method not reported.",
                "Run the media tests to verify actual decoding.", "/stream-checker")


def _teamarr(service):
    info = service.get_status()
    if not info.get("enabled"):
        return _row("teamarr", "Teamarr Preflight", "skipped", "Optional integration disabled.")
    if info.get("last_error") or info.get("last_team_error") or not info.get("running"):
        return _row("teamarr", "Teamarr Preflight", "warning", "Worker stopped or last scan failed.",
                    "Check connection and preflight settings.", "/teamarr-preflight")
    if not info.get("last_scan_at"):
        return _row("teamarr", "Teamarr Preflight", "unknown", "Waiting for the first scan.")
    return _row("teamarr", "Teamarr Preflight", "ok", "Worker running. Last scan reported no error.")


def _shadow(service):
    info = service.get_status()
    if not info.get("enabled"):
        return _row("shadow", "Shadow Monitor", "skipped", "Optional monitor disabled.")
    skipped = int(info.get("watcher_limit_skipped_count", 0))
    watched = int(info.get("watched_count", 0))
    limit = int(info.get("max_concurrent_watchers", 0))
    issue = info.get("configuration_required") or info.get("last_error") or not info.get("running")
    return _row("shadow", "Shadow Monitor", "warning" if issue or skipped else "ok",
                f"{watched} of {limit} slots used · {skipped} channels over capacity.",
                "Check watcher settings and worker status." if issue else
                "Review the watcher limit and provider capacity." if skipped else None, "/shadow-monitor")


def _policies(manager):
    remove_without_revive = 0
    for profile in manager.get_all_profiles():
        rules = profile.get("stream_checking") or {}
        if (rules.get("enabled") and rules.get("silent_audio_check_enabled")
                and rules.get("silent_audio_action") == "remove" and not rules.get("allow_revive", True)):
            remove_without_revive += 1
    if remove_without_revive:
        return _row("policies", "Automation profiles", "warning",
                    f"{remove_without_revive} profiles remove silent streams with automatic revival disabled.",
                    "Confirm that silent streams should stay removed.", "/settings#profiles/silent_audio_check_enabled")
    return _row("policies", "Automation profiles", "ok", "No conflicting silence and revival rules detected.")


def _read_proxy(deps):
    """Single bounded GET. Do not join the normal UDI refresh/retry queue."""
    from apps.core.auth import _get_auth_headers
    config = deps["config"]()
    udi = deps["udi"]()
    if not udi.is_initialized() or not udi.is_network_ready() or udi.is_initialization_pending():
        return None
    if config.get_auth_mode() != "api_key" and not os.getenv("DISPATCHARR_TOKEN"):
        return None
    response = gate.send(requests.get, config.get_base_url().rstrip("/") + "/proxy/ts/status",
                         headers=_get_auth_headers(), allow_redirects=False, timeout=3)
    if response.status_code != 200:
        return None
    return udi.fetcher._process_channels_from_response(response.json())


def _idle(deps, deadline):
    """Fail closed on stale or unavailable playback, queue or automation status."""
    try:
        # A channel can have only a client count or be starting up. Do not
        # infer idle from the absence of a full list of identified viewers.
        proxy = _read_proxy(deps)
        if not isinstance(proxy, dict) or proxy:
            return False
        status = deps["checker"]().get_status()
        if status["checking"] or status["stream_checking_mode"] or any(
            status.get(k) for k in ("single_channel_check_active", "sync_batch_execution_active",
                                    "automation_cycle_active", "queue_execution_active")
        ):
            return False
        queue = status["queue"]
        if queue["queue_size"] or queue["in_progress"]:
            return False
        if deps["automation"]().get_run_status()["state"] == "running":
            return False
        teamarr = deps["teamarr"]().get_status()
        if teamarr.get("active_checks") or teamarr.get("queued_checks") or teamarr.get("queue_active_checks"):
            return False
        if deps["sessions"]().get_active_sessions():
            return False
        return time.monotonic() < deadline
    except Exception:
        return False


def _extended(deps, config):
    deadline = time.monotonic() + 30
    rows, verified = _dispatcharr(config)
    if not verified or not _idle(deps, deadline):
        rows.append(_row("idle", "Media and SQLite tests", "skipped",
                         "Work or playback is active, or idle status could not be verified.",
                         "Verify Dispatcharr access and retry when all checks and viewers are idle."))
        return rows
    rows.append(_integrity())
    if not _idle(deps, deadline):
        rows.append(_row("idle", "Media tests", "skipped", "Idle status changed. Retry when idle."))
        return rows
    from apps.stream.media_diagnostics import run_media_diagnostics
    rows.extend(run_media_diagnostics(deps["checker"]().get_hardware_acceleration_status()))
    return rows


_run_lock = threading.Lock()
_last_extended = None
_local_results = {}


def _cached_local(key, collect):
    # Called under the run lock. Never cache access decisions, viewer or idle state.
    now = time.monotonic()
    cached = _local_results.get(key)
    if cached and now - cached[0] < 15:
        return cached[1]
    result = collect()
    _local_results[key] = (now, result)
    return result


def _inspect(deps, extended):
    rows = []
    try:
        rows.extend(_runtime(deps["readiness"]))
    except Exception:
        rows.append(_row("runtime", "Runtime status", "unknown", "Readiness check unavailable."))
    for key, title, collect in (
        ("schema", "Database migrations", _schema),
        ("data", "Data volume", lambda: _storage(CONFIG_DIR, "data", "Data volume")),
        ("temp", "Temporary storage", lambda: _storage(tempfile.gettempdir(), "temp", "Temporary storage")),
        ("teamarr", "Teamarr Preflight", lambda: _teamarr(deps["teamarr"]())),
        ("shadow", "Shadow Monitor", lambda: _shadow(deps["shadow"]())),
        ("hardware", "Decoding", lambda: _hardware(deps["checker"]())),
        ("policies", "Automation profiles", lambda: _policies(deps["profiles"]())),
    ):
        try:
            cached = key in ("schema", "data", "temp", "policies") and not extended
            rows.append(_cached_local(key, collect) if cached else collect())
        except Exception:
            rows.append(_row(key, title, "unknown", "Status unavailable.", "Check service logs."))
    try:
        config = deps["config"]()
        if extended:
            rows.extend(_extended(deps, config))
        else:
            rows.append(_access(config))
    except Exception:
        rows.append(_row("diagnostics", "Diagnostics", "unknown", "Check could not finish.", "Retry when ready."))
    return {"checked_at": _now(), "extended": extended, "checks": rows,
            "version": _version(deps["version"]().get_json().get("version")), "events": events.snapshot()}


def system_health_response(*, deps, extended=False):
    """One bounded run per app. GET is local only. POST takes no user-supplied paths."""
    global _last_extended
    if not _run_lock.acquire(blocking=False):
        return error_response("A diagnostic is already running.", status_code=409, code="diagnostic_busy")
    try:
        if extended:
            if _last_extended is not None and time.monotonic() - _last_extended < 30:
                return error_response("Please allow 30 seconds between tests.", status_code=429,
                                      code="diagnostic_cooldown")
            _last_extended = time.monotonic()
            _local_results.clear()
        response = jsonify(_inspect(deps, extended))
        response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        _run_lock.release()
