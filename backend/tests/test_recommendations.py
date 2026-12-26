"""Local evidence for all six topics. No checker, scheduler or Dispatcharr calls."""
from datetime import datetime, timedelta, timezone

from flask import Flask
import pytest
from sqlalchemy import event

from apps.api import recommendations
from apps.database.connection import get_session
from apps.database.models import Run, SystemSetting
from apps.telemetry.recommendation_rules import capacity, schedule_overlaps
from apps.telemetry.telemetry_db import save_automation_run_telemetry


def report():
    with Flask(__name__).app_context():
        response = recommendations.recommendations_response()
        assert response.headers["Cache-Control"] == "no-store"
        assert b"private" not in response.data
        data = response.get_json()
        return data, {row["kind"]: row for row in data["items"]}


def full(*, age=0, size=10, provider=8, duration=7200, failed=2, blank=1, outcome="completed",
         selected=(5,), targeted=False, reasons=None, visual=True):
    checked = [dict(stream_id=i + 1, m3u_account_id=provider, stream_name="private",
                    status="dead" if i < failed else "completed",
                    blank_detected=failed <= i < failed + blank if visual else None) for i in range(size)]
    checked.append(dict(stream_id=101, m3u_account_id=provider, from_cache=True,
                        status="dead", blank_detected=True))
    stats = dict(checked_streams=checked, skipped_streams=[dict(id=102, m3u_account_id=provider)])
    if selected is not None:
        stats["score_inputs"] = dict(order=list(selected), targeted=targeted)
    channel = dict(channel_id=12, channel_name="private", steps=[dict(step="Quality Check", details=stats)])
    timing = dict(phases={"wait_s": dict(count=size, max=50)},
                  wait_reasons_s={"provider_capacity": 100} if reasons is None else reasons)
    details = dict(periods=[dict(channels=[channel])], duration=f"{duration}s",
                   job_outcome=outcome, check_timings=timing)
    assert save_automation_run_telemetry(
        "automation_run", details, timestamp=(datetime.now(timezone.utc) - timedelta(days=age)).isoformat())


def snapshot(*pids, source="scheduler", now=None):
    return dict(start_source=source, run_id="private-" + source,
                started_at=(now or datetime.now(timezone.utc)).isoformat(),
                effective_profiles=[dict(period_id=str(pid), profile_name="private") for pid in pids])


def settings(key, value):
    with get_session() as db:
        db.add(SystemSetting(key=key, value=value))
        db.commit()


def test_no_observations_are_not_six_clean_results():
    data, items = report()
    assert set(items) == {"failed", "blank", "duration", "capacity", "schedules", "backup"}
    assert data["checks"] == data["full_checks"] == 0
    assert (datetime.fromisoformat(data["to_day"]) - datetime.fromisoformat(data["from_day"])).days == 6
    assert all(r["status"] == "insufficient" and r["threshold"] and r["sample"] for r in items.values())


def test_all_topics_use_real_counters_with_stable_ids_and_only_one_raw_report():
    full(age=1)
    full()
    settings("streamflow_run_snapshots", [snapshot(9, 10, 10)])
    with get_session() as db:
        statements = []
        def capture(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(db.bind, "before_cursor_execute", capture)
        try:
            data, items = report()
        finally:
            event.remove(db.bind, "before_cursor_execute", capture)
        assert all(sql.lstrip().startswith("SELECT") for sql in statements)
        assert sum("raw_details" in sql for sql in statements) == 1
        assert not any("raw_subentries" in sql for sql in statements)
        latest = db.query(Run.id).order_by(Run.id.desc()).first().id
    assert data["checks"] == data["full_checks"] == 2
    assert all(topic["status"] == "review" for topic in items.values())
    assert items["failed"]["examples"] == [dict(provider_id=8, hits=4, samples=20, affected_runs=2)]
    assert items["blank"]["examples"] == [dict(provider_id=8, hits=2, samples=20, affected_runs=2)]
    assert items["capacity"]["run_id"] == items["backup"]["run_id"] == latest
    assert items["capacity"]["examples"] == [dict(limit="provider")]
    assert items["backup"]["examples"] == [dict(channel_id=12, reason="single")]
    assert items["duration"]["matches"] == items["schedules"]["matches"] == 2


def test_a_verified_zero_differs_from_an_untested_detector():
    for age in (1, 0):
        full(age=age, duration=7199, failed=0, visual=False,
             selected=(5, 6), reasons={"active_viewers": 9999})
    settings("streamflow_run_snapshots", [snapshot(1, 1), snapshot(1, 2, source="manual")])
    _, items = report()
    assert items["blank"]["status"] == "insufficient"
    assert all(row["status"] == "clear" for key, row in items.items() if key != "blank")


def test_no_cross_account_or_partial_or_expired_evidence():
    full(age=1, provider=10)
    full(provider=8, selected=None)
    full(provider=8, outcome="aborted")
    full(provider=8, outcome="completed_degraded")
    full(age=8, provider=8)
    data, items = report()
    assert data["checks"] == 2
    assert all(items[k]["status"] == "insufficient" for k in ("failed", "blank", "backup"))


def test_one_bad_run_is_not_a_recurring_failure_and_targeted_selection_is_unknown():
    full(age=1, failed=6, blank=2)
    full(failed=0, blank=0, targeted=True)
    _, items = report()
    assert items["failed"]["status"] == items["blank"]["status"] == "clear"
    assert items["backup"]["status"] == "insufficient"


@pytest.mark.parametrize("selection,reason", [
    ((1, 2, 5), "failed_alternatives"),
    ((1, 2), "no_working"),
    ((5, 101), None),  # cached
    ((5, 3), None),  # flagged for black video, not confirmed failed
    ((5, 102), None),  # skipped
    ((5, 404), None),  # not recorded
])
def test_backup_requires_evidence_for_selected_alternatives(selection, reason):
    full(selected=selection)
    item = report()[1]["backup"]
    assert item["status"] == ("review" if reason else "insufficient")
    if reason:
        assert item["examples"] == [dict(channel_id=12, reason=reason)]


def test_large_report_never_falls_back_to_an_older_selection(monkeypatch):
    full(age=1)
    full()
    monkeypatch.setattr(recommendations, "MAX_REPORT_BYTES", 1)
    data, items = report()
    assert data["report_unavailable"]
    assert items["capacity"]["status"] == items["backup"]["status"] == "insufficient"
    assert items["failed"]["status"] == "review"


@pytest.mark.parametrize("waits,reasons,expected", [
    (9, {"global_worker_limit": 500}, "insufficient"),
    (10, {}, "insufficient"),
    (10, {"provider_capacity": None}, "insufficient"),
    (10, {"provider_capacity": 99, "active_viewers": 900}, "clear"),
    (10, {"provider_capacity": 25, "global_worker_limit": 75}, "review"),
])
def test_capacity_needs_attributed_waits(waits, reasons, expected):
    timing = dict(phases={"wait_s": dict(count=waits, max=50)}, wait_reasons_s=reasons)
    result = capacity(1, {"check_timings": timing})
    assert result["status"] == expected
    if expected == "review":
        assert result["examples"] == [dict(limit="global")]


@pytest.mark.parametrize("reasons,expected", [
    ({"checking_capacity": 100}, "checker"),
    ({"checking_capacity": 60, "global_worker_limit": 40}, "checker"),
    ({"checking_capacity": 25, "provider_capacity": 75}, "provider"),
    ({"checking_capacity": 25, "global_worker_limit": 75}, "global"),
    ({"checking_capacity": 99, "active_viewers": 400, "shadow_watchers": 300}, None),
])
def test_internal_account_waits_count_without_treating_them_as_external(reasons, expected):
    timing = dict(phases={"wait_s": dict(count=10, max=50)}, wait_reasons_s=reasons)
    result = capacity(1, {"check_timings": timing})
    assert result["examples"] == ([dict(limit=expected)] if expected else [])
    assert result["status"] == ("review" if expected else "clear")
    assert "Account slots in use by checks" in result["sample"]


def test_missing_or_unreadable_timing_does_not_invent_zero_waits():
    for timing in (None, [], {"phases": {"wait_s": "unknown"}}):
        assert capacity(3, {"check_timings": timing})["status"] == "insufficient"
    recorded = dict(phases={"wait_s": dict(count=10, max=0)}, wait_reasons_s={})
    assert capacity(3, {"check_timings": recorded})["status"] == "clear"


def test_actual_due_period_deferrals_are_distinct_from_grace_and_manual_runs():
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    skips = [
        dict(reason="run_all_due_disabled", skipped_at=now.isoformat()),
        dict(reason="global_catch_up_cap", skipped_at=now.isoformat()),
        dict(reason="missed_run_grace", skipped_at=now.isoformat()),
        dict(reason="global_catch_up_cap", skipped_at=(start - timedelta(hours=1)).isoformat()),
    ]
    snapshots = [snapshot(1, 2, source="manual", now=now), dict(snapshot(2, 3, now=now), snapshot_truncated=True)]
    assert schedule_overlaps(snapshots, {}, start, now)["status"] == "insufficient"
    settings("automation_state", {"period_skip_history": {"11": skips}})
    assert report()[1]["schedules"]["examples"] == [dict(period_id=11, events=2)]
