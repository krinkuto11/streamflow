"""Provider trends stay independent of assignment changes and raw log size."""
from datetime import datetime, timedelta, timezone
import json

from flask import Flask
import pytest
from sqlalchemy import event

from apps.api.provider_analytics import _names, provider_analytics_response
from apps.database.connection import get_session
from apps.database.models import Run, StreamTelemetry, SystemSetting
from apps.stream.checker.provider_reports import bind_report_accounts
from apps.telemetry.check_results import check_results
from apps.telemetry.provider_totals import PREFIX, prune_provider_totals
from apps.telemetry.telemetry_api import telemetry_bp
from apps.telemetry.telemetry_db import save_automation_run_telemetry, save_generic_telemetry


def overview(**args):
    with Flask(__name__).app_context():
        return provider_analytics_response(args=args).get_json()


@pytest.mark.parametrize("offset", [-8, 1, 2, 10])
@pytest.mark.parametrize("explicit", [True, False])
def test_local_log_time_uses_utc_for_queries_and_daily_counters(monkeypatch, offset, explicit):
    from apps.telemetry import telemetry_db

    zone = timezone(timedelta(hours=offset))
    instant = datetime.now(timezone.utc).replace(hour=23 if offset > 0 else 0, minute=30) - timedelta(days=1)
    wall = instant.astimezone(zone)

    class LocalTime(datetime):
        def astimezone(self, tz=None):
            current = self if self.tzinfo else self.replace(tzinfo=zone)
            return datetime.astimezone(current, tz)

    monkeypatch.setattr(telemetry_db, 'datetime', LocalTime)
    local = wall.replace(tzinfo=None).isoformat()
    # Explicit offsets take precedence over the container's local zone.
    timestamp = instant.astimezone(timezone(timedelta(hours=-offset))).isoformat() if explicit else local
    group = dict(group='check', items=[dict(channel_id=1, stats=dict(stream_details=[
        dict(stream_id=2, m3u_account_id=7, status='completed')]))])
    save_generic_telemetry('batch_stream_check', {}, [group], timestamp)
    with get_session() as db:
        run = db.query(Run).one()
        assert run.timestamp == instant.replace(tzinfo=None)
        assert db.get(SystemSetting, f'{PREFIX}{instant.date().isoformat()}:{run.id:019d}') is not None


def test_inventory_provider_names_redact_credentials_without_losing_normal_labels(monkeypatch):
    from unittest.mock import Mock
    from apps import udi

    inventory = Mock()
    inventory.get_m3u_accounts.return_value = [
        {"id": i, "name": label} for i, label in enumerate(
            ("token=private", "Bearer private", "https://private", "API_KEY = private", "News & Sport"), 1)
    ]
    monkeypatch.setattr(udi, "get_udi_manager", lambda: inventory)
    assert _names() == {"5": "News & Sport"}


def full(rows, skipped=None, age=0, channel="Example"):
    details = {"periods": [{"channels": [{"channel_id": 1, "channel_name": channel, "steps": [
        {"step": "Quality Check", "details": {"checked_streams": rows, "skipped_streams": skipped or []}},
    ]}]}]}
    at = (datetime.now(timezone.utc) - timedelta(days=age)).isoformat()
    assert save_automation_run_telemetry("automation_run", details, timestamp=at)


@pytest.fixture(autouse=True)
def labels(monkeypatch):
    monkeypatch.setattr("apps.api.provider_analytics._names", lambda: {"7": "Renamed", "8": "Renamed"})


def test_same_names_stay_distinct_and_measured_denominators_match_saved_run():
    full([
        dict(stream_id=1, status="completed", m3u_account="OLD", silent_audio_detected=True,
             provider_check=dict(account_id=7, wait_s=1, recheck_wait_s=.5, retries=2)),
        dict(stream_id=2, status="blank", m3u_account_id="7", freeze_detected=True,
             provider_check=dict(wait_s=0, retries=0)),
        dict(stream_id=3, status="dead", m3u_account_id=8),
        dict(stream_id=4, status="completed", from_cache=True, m3u_account_id=7),
        dict(stream_id=5, status="completed", m3u_account="7"),
    ], [dict(id=4, m3u_account_id=7), dict(id=6, m3u_account_id=8)])
    result = overview()
    assert result["unassigned"] == 1
    first, second = result["providers"]
    assert first["name"] == second["name"] == "Renamed"
    assert (first["id"], second["id"]) == (7, 8)
    a, b = first["periods"]["7"], second["periods"]["7"]
    assert (a["success_rate"], a["measured"], a["unchecked"]) == (50, 2, 1)
    assert (a["avg_wait_s"], a["wait_samples"], a["retries"], a["retry_samples"]) == (.75, 2, 2, 2)
    assert (a["silence"], a["blank"], a["freeze"], a["silence_samples"]) == (1, 1, 1, 1)
    assert b["avg_wait_s"] is b["retries"] is b["silence"] is None
    assert b["failed"] == b["unchecked"] == 1 and b["success_rate"] == 0
    assert overview(provider_id="7", issue="blank")["matches"] == 1
    assert overview(provider_id="8", issue="blank")["matches"] == 0
    with get_session() as db:
        raw = db.query(Run).one()
        actual = check_results(raw)["counts"]
        for tag in ("blank", "freeze", "silence", "failed", "quality", "unchecked"):
            assert actual[tag] == (a[tag] or 0) + (b[tag] or 0)
        assert sorted(set(value for value, in db.query(StreamTelemetry.provider_id) if value)) == [7, 8]
        assert "OLD" not in json.dumps(db.query(SystemSetting).filter(SystemSetting.key.startswith(PREFIX)).one().value)


@pytest.mark.parametrize("kind", ["single_channel_check", "batch_stream_check"])
def test_inventory_ids_cover_cache_and_skipped_even_after_history_expires(kind):
    rows = [{"stream_id": 1, "from_cache": True}, {"stream_id": 2, "provider_check": {"account_id": 8},
                                                  "status": "completed"}]
    skipped = [{"id": 3, "skip_reason": "viewer"}]
    bind_report_accounts([{"id": i, "m3u_account": "7"} for i in [1, 2, 3]], rows, skipped)
    assert rows[0]["m3u_account_id"] == 7 and "m3u_account_id" not in rows[1]
    stats = {"stream_details": rows, "skipped_streams": skipped}
    save_generic_telemetry(kind, {}, [{"group": "check", "items": [{"channel_id": 1, "stats": stats}]}],
                           timestamp=(datetime.now(timezone.utc) - timedelta(days=12)).isoformat())
    result = overview(days="30", provider_id=7, compare_id=8)
    first, second = result["providers"]
    assert first["periods"]["30"]["unchecked"] == 2
    assert first["periods"]["30"]["success_rate"] is None
    assert second["periods"]["7"]["measured_days"] == 0
    assert second["periods"]["30"]["measured_days"] == 1
    assert not any(row["retained"] for row in result["runs"])
    assert overview()["matches"] == 0
    with get_session() as session:
        today = datetime.now(timezone.utc).date()
        session.add(SystemSetting(key="other", value={"unrelated": True}))
        session.commit()
        prune_provider_totals(session, today + timedelta(days=18))
        assert not session.query(SystemSetting).filter(SystemSetting.key.startswith(PREFIX)).count()
        assert session.get(SystemSetting, "other").value["unrelated"]


def test_overview_never_reads_raw_reports_and_only_explicit_detail_opens_one():
    full([{"stream_id": 1, "status": "dead", "m3u_account_id": 7}])
    with get_session() as db:
        old = Run(run_type="automation_run", raw_details=db.query(Run).one().raw_details)
        db.add(old)
        db.commit()
        selected, statements = old.id, []
        def capture(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(db.bind, "before_cursor_execute", capture)
        try:
            assert overview()["latest_unindexed"] == selected
            app = Flask(__name__)
            app.register_blueprint(telemetry_bp)
            assert app.test_client().get("/global").status_code == 200
            assert not any("raw_details" in sql or "raw_subentries" in sql for sql in statements)
            assert overview(run_id=selected)["runs"][0]["failed"] == 1
            assert sum("raw_details" in sql for sql in statements) == 1
        finally:
            event.remove(db.bind, "before_cursor_execute", capture)


def test_latest_channel_label_is_searchable_once():
    full([], channel="Old")
    full([], channel="New")
    app = Flask(__name__)
    app.register_blueprint(telemetry_bp)
    assert app.test_client().get("/channels/list").get_json()["data"] == [{"id": 1, "name": "New"}]


def test_channel_history_never_labels_cached_or_failed_candidates_as_working():
    full([{"stream_id": 1, "status": "dead", "m3u_account_id": 7},
          {"stream_id": 2, "status": "completed", "from_cache": True, "m3u_account_id": 7}])
    app = Flask(__name__)
    app.register_blueprint(telemetry_bp)
    row, = app.test_client().get("/channels/1?days=7").get_json()["data"]
    assert row["offline"] and row["classified"]
    assert row["available_streams"] == 0 and row["dead_streams"] == 1
    assert row["timestamp"].endswith("+00:00")


def test_day_filter_and_pagination_select_the_requested_provider_runs():
    full([{"stream_id": n, "status": "completed", "m3u_account_id": n} for n in range(1, 36)])
    result = overview()
    assert len(result["runs"]) == 30 and result["matches"] == 35
    next_page = overview(date=result["to_day"], issue="working", page="2")
    assert len(next_page["runs"]) == 5
    assert len({r["provider_id"] for r in [*result["runs"], *next_page["runs"]]}) == 35
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    assert not overview(date=yesterday.isoformat())["runs"]


def test_rejects_bad_queries():
    with Flask(__name__).app_context():
        for args in ({"days": 31}, {"date": "no"}, {"issue": "bad"}, {"run_id": -1},
                     {"provider_id": "name"}, {"provider_id": 1, "compare_id": 1}, {"page": 0}):
            assert provider_analytics_response(args=args)[1] == 400
