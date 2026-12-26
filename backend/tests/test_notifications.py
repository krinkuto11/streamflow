"""Exercise the local status projection without opening streams or network connections."""
from datetime import datetime
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from sqlalchemy.exc import OperationalError

from apps.api import notification_summary as feed
from apps.api import web_api
from apps.core import auth
from apps.core.dispatcharr_gate import DispatcharrHeaders, _target_id, gate
from apps.core.notifications import warnings_history
from apps.database import connection
from apps.database.models import Run
from apps.stream.shadow.discovery import ShadowDiscoveryMixin


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(warnings_history, "_latest", {})
    monkeypatch.setattr(gate, "_pause", {})
    monkeypatch.setattr(gate, "_restored_pause", False)
    monkeypatch.setattr(gate, "_cooldowns", {})
    monkeypatch.setattr(gate, "_pending", False)
    monkeypatch.setattr(gate, "_target", None)
    monkeypatch.setattr(gate, "generation", 0)
    config = SimpleNamespace(get_base_url=lambda: "http://dispatcharr.test")
    monkeypatch.setattr(web_api, "get_dispatcharr_config", lambda: config)
    return web_api.app.test_client()


STATUS = "/api/dispatcharr/access-status"


def test_cache_shares_immutable_metadata_but_not_warnings_or_response_objects(client, monkeypatch):
    with connection.get_session() as db:
        db.add(Run(run_type="automation_run", job_outcome="completed"))
        db.commit()
    reads = Mock(wraps=feed._read_checks)
    monkeypatch.setattr(feed, "_read_checks", reads)
    first = feed.notification_summary()
    first["runs"][0]["id"] = 12345
    warnings_history.record("cooldown")
    second = client.get(STATUS + "?notifications=1").get_json()["notifications"]
    assert second["runs"][0]["id"] == 1
    assert second["warnings"][0]["kind"] == "cooldown"
    assert reads.call_count == 1


def test_cache_notices_appends_and_retention_on_next_poll(client, monkeypatch):
    reads = Mock(wraps=feed._read_checks)
    monkeypatch.setattr(feed, "_read_checks", reads)

    def ids():
        return [r["id"] for r in feed.notification_summary()["runs"]]

    assert ids() == ids() == []
    with connection.get_session() as db:
        db.add_all([Run(run_type="batch_stream_check", job_outcome="completed") for _ in range(3)])
        db.commit()
        assert ids() == [3, 2, 1]
        db.query(Run).filter(Run.id == 2).delete()
        db.commit()
        assert ids() == [3, 1]
        db.query(Run).filter(Run.id == 1).delete()
        db.add(Run(run_type="single_channel_check", job_outcome="failed"))
        db.commit()
        assert ids() == [4, 3]
        db.query(Run).delete()
        db.commit()
        assert ids() == []
    assert reads.call_count == 5


def test_cache_expires_and_does_not_hide_read_errors(client, monkeypatch):
    now = 0
    monkeypatch.setattr(feed, "time", SimpleNamespace(monotonic=lambda: now))
    with connection.get_session() as db:
        db.add(Run(run_type="batch_stream_check", job_outcome="completed"))
        db.commit()
        assert feed.notification_summary()["runs"][0]["outcome"] == "completed"
        db.query(Run).update({"job_outcome": "failed"})
        db.commit()
    now = 301
    with monkeypatch.context() as patch:
        patch.setattr(feed, "_read_checks", Mock(side_effect=OperationalError("sensitive", {}, None)))
        assert feed.notification_summary()["runs"] is None
    assert feed.notification_summary()["runs"][0]["outcome"] == "failed"


def test_restored_pause_only_warns_once_for_the_matching_target(client, monkeypatch):
    stored = {"target": _target_id("http://old.test"), "reason": "invalid_api_key"}
    db = Mock()
    db.get_system_setting.return_value = stored
    monkeypatch.setattr("apps.database.manager.get_db_manager", lambda: db)
    gate._pause = None
    result = client.get(STATUS + "?notifications=1").get_json()
    assert not result["paused"] and not result["notifications"]["warnings"]
    config = SimpleNamespace(get_base_url=lambda: "http://old.test")
    for _ in range(2):
        assert gate.status(config)["paused"]
    entry, = warnings_history.snapshot()
    assert entry["count"] == 1 and entry["kind"] == "invalid_api_key"


def test_status_is_opt_in_and_only_projects_recent_checks(client):
    with connection.get_session() as db:
        for i in range(25):
            db.add(Run(run_type="automation_run", job_outcome="completed", timestamp=datetime(2026, 1, 1),
                       raw_details="sensitive", raw_subentries="sensitive", job_subject_ref="sensitive"))
        db.add_all([Run(run_type="single_channel_check", job_outcome="failed"),
                    Run(run_type="batch_stream_check", job_outcome="completed_degraded"),
                    Run(run_type="automation_run", job_outcome="sensitive"),
                    Run(run_type="sensitive", job_outcome="completed")])
        db.commit()
    assert client.get(STATUS).get_json() == {"paused": False, "reason": None, "retry_after": 0}
    response = client.get(STATUS + "?notifications=1")
    assert response.headers["Cache-Control"] == "no-store"
    assert b"sensitive" not in response.data
    rows = response.get_json()["notifications"]["runs"]
    assert len(rows) == 20
    assert [row["outcome"] for row in rows[:2]] == ["completed_degraded", "failed"]
    assert rows[-1] == dict(id=8, at=1767225600000, kind="automation_run", outcome="completed")


def test_failure_does_not_break_access_or_disclose_the_error(client, monkeypatch):
    monkeypatch.setattr(connection, "get_session", Mock(side_effect=OperationalError("sensitive", {}, None)))
    warnings_history.record("arbitrary")
    warnings_history.record("admin_required")
    result = client.get(STATUS + "?notifications=1").get_json()
    assert not result["paused"]
    assert result["notifications"]["runs"] is None
    assert [r["kind"] for r in result["notifications"]["warnings"]] == ["admin_required"]
    assert "sensitive" not in json.dumps(result)


def test_coalescing_preserves_read_identity_until_a_quiet_period(client, monkeypatch):
    now = 1000000000
    monkeypatch.setattr("apps.core.notifications.time.time_ns", lambda: now)
    warnings_history.record("cooldown")
    first, = warnings_history.snapshot()
    now += 10**9
    warnings_history.record("cooldown")
    assert first["count"] == 1
    assert warnings_history.snapshot() == [dict(kind="cooldown", count=2, first=1000, at=2000)]
    now += 300 * 10**9
    warnings_history.record("cooldown")
    assert warnings_history.snapshot() == [dict(kind="cooldown", count=1, first=302000, at=302000)]


def test_transient_errors_survive_recovery_but_ignore_previews_and_suppressed_calls(client):
    url = "http://dispatcharr.test/api/accounts/users/me/"
    call = Mock(side_effect=requests.Timeout("sensitive"))
    for preview in (True, False):
        gate._cooldowns.clear()
        with pytest.raises(requests.Timeout):
            gate.send(call, url, headers=DispatcharrHeaders({}, preview=preview))
        if preview:
            assert not warnings_history.snapshot()
    gate._defer("http://dispatcharr.test")
    gate._cooldowns.clear()
    response = client.get(STATUS + "?notifications=1")
    warning, = response.get_json()["notifications"]["warnings"]
    assert warning["kind"] == "cooldown" and warning["count"] == 1
    assert b"sensitive" not in response.data and b"dispatcharr.test" not in response.data


@pytest.mark.parametrize("failure", [requests.Timeout(), requests.ConnectionError(), 401])
def test_saved_password_login_only_records_the_failed_attempt(client, monkeypatch, failure):
    config = Mock()
    config.get_auth_mode.return_value = "password"
    config.get_base_url.return_value = "http://dispatcharr.test"
    config.get_username.return_value = config.get_password.return_value = "sensitive"
    monkeypatch.setattr(auth, "get_dispatcharr_config", lambda: config)
    if failure == 401:
        response = requests.Response()
        response.status_code = 401
        response._content = b"sensitive"
        failure = requests.HTTPError(response=response)
    monkeypatch.setattr(requests, "post", Mock(side_effect=failure))
    assert not auth._login_once()
    if gate._cooldowns:
        assert not auth._login_once()
    warning, = warnings_history.snapshot()
    assert warning["kind"] == "login_failed" and warning["count"] == 1
    assert "sensitive" not in json.dumps(warning)


def test_capacity_only_for_skipped_viewers_and_no_viewer_identity(client):
    service = ShadowDiscoveryMixin()
    service._active_probes = set()
    service._persistent_watchers = set()
    rows = [dict(channel_uuid=f"sensitive-{n}", real_client_count=1, channel_name="sensitive") for n in range(2)]
    for grace in (True, False):
        rows[-1]["viewer_left_grace_active"] = grace
        selected = service._select_watcher_targets_locked(rows, {"max_concurrent_watchers": 1}, single_pass=False)
        assert selected == rows[:1]
        assert len(warnings_history.snapshot()) == int(not grace)
    assert warnings_history.snapshot()[0]["kind"] == "watcher_limit"
    assert "sensitive" not in json.dumps(warnings_history.snapshot())
