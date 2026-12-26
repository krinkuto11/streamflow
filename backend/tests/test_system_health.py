"""Only simulated checks here. Media acceptance runs in the native image."""

import json
import logging
from unittest.mock import Mock, patch

import pytest
from flask import Flask, jsonify
from sqlalchemy import create_engine

from apps.api import system_health as health


@pytest.fixture
def deps(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///" + (tmp_path / "db").as_posix())
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE schema_migrations(version INTEGER)")
        for migration in health.MIGRATIONS:
            conn.exec_driver_sql("INSERT INTO schema_migrations VALUES (?)", (migration.version,))
    monkeypatch.setattr(health, "DB_PATH", tmp_path / "db")
    monkeypatch.setattr(health, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(health, "get_engine", lambda: engine)
    monkeypatch.setattr(health, "_local_results", {})
    monkeypatch.setattr(health, "_last_extended", None)
    monkeypatch.setattr(health.gate, "status", Mock(return_value={"paused": False, "retry_after": 0}))
    monkeypatch.setattr(health, "events", health.DiagnosticEvents())
    values = {name: Mock() for name in ("config", "udi", "checker", "automation", "shadow", "teamarr", "profiles", "sessions")}
    values["sessions"]().get_active_sessions.return_value = []
    values["config"]().get_auth_mode.return_value = "api_key"
    values["profiles"]().get_all_profiles.return_value = []
    values["udi"]().is_initialized.return_value = True
    values["udi"]().is_network_ready.return_value = True
    values["udi"]().is_initialization_pending.return_value = False
    values["udi"]().fetcher._process_channels_from_response.return_value = {}
    values["checker"]().get_status.return_value = {
        "checking": False, "stream_checking_mode": False, "queue": {"queue_size": 0, "in_progress": 0},
    }
    values["checker"]().get_hardware_acceleration_status.return_value = {"config": {"enabled": False}}
    values["automation"]().get_run_status.return_value = {"state": "idle"}
    values["shadow"]().get_status.return_value = {"enabled": False}
    values["shadow"]().get_viewer_snapshot.return_value = ("watcher", {})
    values["teamarr"]().get_status.return_value = {"enabled": False}
    values["version"] = lambda: jsonify(version="dev-20261226")
    values["readiness"] = lambda: (jsonify(checks={name: {"ready": True} for name in (
        "database", "dispatcharr_config", "udi", "services")}), 200)
    with Flask(__name__).app_context():
        yield values
    engine.dispose()


def by_id(report):
    return {row["id"]: row for row in report["checks"]}


def test_not_ready_still_exposes_individual_check_results(deps):
    deps["readiness"] = lambda: (jsonify(checks={name: {"ready": name != "udi"} for name in (
        "database", "dispatcharr_config", "udi", "services")}), 503)
    rows = by_id(health.system_health_response(deps=deps).get_json())
    assert rows["database"]["status"] == "ok"
    assert rows["udi"]["status"] == "warning"


def test_quick_report_no_network_or_media(deps):
    with patch.object(health.requests, "get", side_effect=AssertionError) as request, \
            patch("apps.stream.media_diagnostics.run_media_diagnostics") as media:
        response = health.system_health_response(deps=deps)
        assert response.headers["Cache-Control"] == "no-store"
        rows = by_id(response.get_json())
        assert rows["database"]["status"] == rows["data"]["status"] == rows["schema"]["status"] == "ok"
        assert rows["hardware"]["status"] == "ok"
        assert rows["shadow"]["status"] == rows["teamarr"]["status"] == "skipped"
        assert rows["access"]["status"] == "unknown"
        health.system_health_response(deps=deps)
        deps["profiles"]().get_all_profiles.assert_called_once()
        request.assert_not_called()
        media.assert_not_called()


def test_no_free_text_from_status_or_logs(deps):
    canary = "SECRET-447 https://person:token@192.0.2.3/stream Authorization Bearer abc"
    deps["version"] = lambda: jsonify(version=canary)
    deps["shadow"]().get_status.return_value = {
        "enabled": True, "running": True, "last_error": {"message": canary}, "watcher_limit_skipped_count": 4,
    }
    deps["teamarr"]().get_status.side_effect = ValueError(canary)
    deps["checker"]().get_hardware_acceleration_status.return_value = {
        "config": {"enabled": True, "device": canary}, "error": {"message": canary},
    }
    deps["profiles"]().get_all_profiles.return_value = [{"name": canary, "stream_checking": {
        "enabled": True, "silent_audio_check_enabled": True, "silent_audio_action": "remove", "allow_revive": False,
    }}]
    rec = logging.LogRecord("apps.stream." + canary, logging.WARNING, canary, 2, canary, (), None)
    for _ in range(50):
        health.events.handle(rec)
    report = health.system_health_response(deps=deps).get_json()
    assert len(report["events"]) == 25
    assert report["events"][0]["area"] == "stream"
    assert not any(word in json.dumps(report) for word in ["SECRET", "192.0.2.3", "Bearer", "Authorization"])
    rows = by_id(report)
    assert rows["teamarr"]["status"] == "unknown"
    assert rows["policies"]["status"] == rows["shadow"]["status"] == "warning"


@pytest.mark.parametrize("blocked", [{"paused": True}, {"paused": False, "retry_after": 5}])
def test_no_credential_retry_while_paused(deps, blocked):
    health.gate.status.return_value = blocked
    with patch("apps.core.auth._get_auth_headers") as headers, patch.object(health.requests, "get") as get:
        rows = by_id(health.system_health_response(deps=deps, extended=True).get_json())
        assert rows["idle"]["status"] == "skipped"
        get.assert_not_called()
        headers.assert_not_called()


@pytest.mark.parametrize("busy", ["automation", "checker", "queued", "preflight", "viewer", "monitor", "no_proxy", "no_udi"])
def test_idle_guard(deps, busy):
    if busy == "automation":
        deps["automation"]().get_run_status.return_value["state"] = "running"
    elif busy == "checker":
        deps["checker"]().get_status.return_value["checking"] = True
    elif busy == "queued":
        deps["checker"]().get_status.return_value["queue"]["queue_size"] = 2
    elif busy == "preflight":
        deps["teamarr"]().get_status.return_value["active_checks"] = [1]
    elif busy == "viewer":
        deps["udi"]().fetcher._process_channels_from_response.return_value = {"1": {"client_count": 1}}
    elif busy == "monitor":
        deps["sessions"]().get_active_sessions.return_value = [1]
    elif busy == "no_proxy":
        deps["udi"]().fetcher._process_channels_from_response.side_effect = RuntimeError("no")
    elif busy == "no_udi":
        deps["udi"]().is_initialized.return_value = False
    deps["config"]().get_base_url.return_value = "https://example.invalid"
    with patch.object(health, "_dispatcharr", return_value=([], True)), \
            patch("apps.core.auth._get_auth_headers", return_value={}), \
            patch.object(health.gate, "send", return_value=Mock(status_code=200)), \
            patch.object(health, "_integrity") as database, patch("apps.stream.media_diagnostics.run_media_diagnostics") as media:
        rows = by_id(health.system_health_response(deps=deps, extended=True).get_json())
        assert rows["idle"]["status"] == "skipped"
        database.assert_not_called()
        media.assert_not_called()


def test_verified_extended_check_and_cooldown(deps):
    deps["config"]().get_base_url.return_value = "https://example.invalid"
    with patch("apps.core.auth._get_auth_headers", return_value={}), \
            patch("apps.core.auth._validate_auth_headers", return_value=True), \
            patch.object(health.gate, "send", return_value=Mock(status_code=200)) as probe, \
            patch.object(health.requests, "get") as version, \
            patch("apps.stream.media_diagnostics.run_media_diagnostics", return_value=[]) as media:
        version.return_value.status_code = 200
        version.return_value.json.return_value = {"version": "0.35.0"}
        rows = by_id(health.system_health_response(deps=deps, extended=True).get_json())
        assert rows["access"]["status"] == rows["compatibility"]["status"] == rows["integrity"]["status"] == "ok"
        assert health.system_health_response(deps=deps, extended=True)[1] == 429
        media.assert_called_once_with({"config": {"enabled": False}})
        assert probe.call_count == 2 and probe.call_args.kwargs["timeout"] == 3
        version.assert_called_once_with("https://example.invalid/api/core/version/", allow_redirects=False, timeout=3)


def test_one_diagnostic_at_a_time(deps):
    with health._run_lock:
        assert health.system_health_response(deps=deps, extended=True)[1] == 409
    assert health.system_health_response(deps=deps).status_code == 200
