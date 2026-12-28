"""The filter applies to the whole time range before the result is paged."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask
from sqlalchemy import text
from werkzeug.datastructures import MultiDict

from apps.api.telemetry_handlers import export_changelog_run_response, get_changelog_response
from apps.telemetry.telemetry_db import Run, get_session


def _read(**filters):
    with Flask(__name__).app_context():
        return get_changelog_response(request_args=MultiDict(filters)).get_json()


def test_source_and_action_filter_precede_pagination_and_reset():
    now = datetime.utcnow()
    with get_session() as session:
        # All ten newest runs match the action but not the source.
        session.add_all([
            Run(run_type="single_channel_check", timestamp=now, raw_details='{"channel_id": 8}')
            for _ in range(10)
        ])
        session.add_all([
            Run(run_type="single_channel_check", timestamp=now - timedelta(hours=1),
                raw_details='{"run_mode":"teamarr_preflight"}'),
            Run(run_type="automation_run", timestamp=now - timedelta(hours=2),
                raw_subentries='[{"label":"Preflight"}]'),
            Run(run_type="single_channel_check", timestamp=now - timedelta(days=9),
                raw_details='{"run_mode":"teamarr_preflight"}'),
        ])
        session.commit()

    match = _read(action="single_channel_check", source="teamarr_preflight")
    assert (match["total"], match["total_pages"]) == (1, 1)
    assert match["data"][0]["details"]["run_mode"] == "teamarr_preflight"
    first = _read(source="teamarr_preflight", limit=1)
    assert (first["total"], first["total_pages"]) == (2, 2)
    assert _read(source="teamarr_preflight", page=2, limit=1)["data"][0]["action"] == "automation_run"
    assert _read(action="playlist_refresh", source="teamarr_preflight")["total"] == 0
    unfiltered = _read()
    assert (unfiltered["total"], unfiltered["total_pages"], len(unfiltered["data"])) == (12, 2, 10)
    assert {row["id"] for row in unfiltered["data"]}.isdisjoint(
        row["id"] for row in _read(page=2)["data"]
    )


def test_teamarr_filter_uses_run_origin_before_counting_and_paging():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session() as session:
        # Both ordinary full runs and manual checks capture Teamarr status.
        for _ in range(6):
            session.add(Run(run_type="automation_run", timestamp=now, raw_details=json.dumps({
                "run_snapshot": {"run_mode": "full_run", "teamarr_status": {"event_window_active": True}},
            })))
            session.add(Run(run_type="single_channel_check", timestamp=now, raw_details=json.dumps({
                "run_mode": "single_channel_check", "run_profile_name": "Teamarr Preflight",
                "run_snapshot": {"teamarr_status": {"preflight_context": False}},
            }), raw_subentries='[{"label":"Preflight"}]'))
        session.add_all([
            Run(run_type="automation_run", timestamp=now, raw_details='{"run_snapshot":{"teamarr_status":{}}}'),
            Run(run_type="global_check", timestamp=now, raw_subentries='[{"channel_name":"Teamarr Preflight"}]'),
            Run(run_type="single_channel_check", timestamp=now - timedelta(minutes=1),
                raw_details='{"run_mode":"teamarr_preflight"}'),
            Run(run_type="single_channel_check", timestamp=now - timedelta(minutes=2),
                raw_details='{"run_snapshot":{"run_mode":"teamarr_preflight"}}'),
            Run(run_type="single_channel_check", timestamp=now - timedelta(minutes=3),
                raw_details='{"run_snapshot":{"start_source":"teamarr_preflight"}}'),
            Run(run_type="automation_run", timestamp=now - timedelta(minutes=4),
                raw_subentries='[{"items":[{"label":"Teamarr Preflight"}]}]'),
        ])
        session.commit()

    first = _read(source="teamarr_preflight", limit=3)
    assert (first["total"], first["total_pages"]) == (4, 2)
    assert [row["action"] for row in first["data"]] == ["single_channel_check"] * 3
    assert first["data"] == _read(source="teamarr_preflight", action="single_channel_check")["data"]
    second = _read(source="teamarr_preflight", limit=3, page=2)
    assert [row["action"] for row in second["data"]] == ["automation_run"]


def test_teamarr_filter_skips_unreadable_history_with_incidental_marker_text():
    with get_session() as session:
        session.add(Run(run_type="single_channel_check", raw_details="invalid legacy JSON",
                        raw_subentries="incomplete preflight"))
        session.commit()

    assert _read(source="teamarr_preflight")["total"] == 0


@pytest.mark.parametrize("offset_minutes", [None, 330, -210])
def test_changelog_and_export_preserve_the_instant_of_stored_run_times(offset_minutes, monkeypatch):
    monkeypatch.setattr("apps.api.telemetry_handlers._provider_reference_context", lambda: {})
    instant = datetime.now(timezone.utc) - timedelta(days=1)
    with get_session() as session:
        run = Run(timestamp=instant.replace(tzinfo=None), raw_details='{"checked_streams":[{"stream_id":5}]}')
        session.add(run)
        session.flush()
        run_id = run.id
        expected = instant
        if offset_minutes is not None:
            # Use an actual legacy SQLite value. The ORM strips offsets on a normal write.
            expected = instant.astimezone(timezone(timedelta(minutes=offset_minutes)))
            session.execute(text("UPDATE runs SET timestamp=:value WHERE id=:id"),
                            {"value": expected.isoformat(sep=" "), "id": run_id})
        session.commit()

    assert _read()["data"][0]["timestamp"] == expected.isoformat()
    with Flask(__name__).app_context():
        response = export_changelog_run_response(run_id=run_id, request_args=MultiDict({"format": "json"}))
    assert response.get_json()["streams"][0]["run_timestamp"] == expected.isoformat()


@pytest.mark.parametrize("source, expected", [
    ("single_checks", ["single_channel_check"]),
    ("full_runs", ["batch_stream_check", "global_check", "automation_run"]),
    ("dead_revive", ["single_channel_check", "automation_run"]),
    ("blank_freeze_loop", ["batch_stream_check", "single_channel_check"]),
    ("teamarr_preflight", ["global_check"]),
])
def test_source_filters_preserve_legacy_text_and_action_matching(source, expected):
    now = datetime.utcnow()
    with get_session() as session:
        session.add_all([
            Run(run_type="automation_run", timestamp=now, raw_details=json.dumps({"streams_revived": 1})),
            Run(run_type="single_channel_check", timestamp=now, raw_subentries='[{"dead_stream":"Freeze"}]'),
            Run(run_type="global_check", timestamp=now, job_category="teamarr"),
            Run(run_type="batch_stream_check", timestamp=now, raw_details='{"LOOP":true}'),
            Run(run_type="playlist_refresh", timestamp=now, raw_details='{"note":"deadXstream"}'),
        ])
        session.commit()
    assert [row["action"] for row in _read(source=source)["data"]] == expected


def test_unrequested_page_is_not_materialized():
    now = datetime.utcnow()
    with get_session() as session:
        session.add_all([
            Run(timestamp=now, raw_details='{"ok":true}'),
            Run(timestamp=now - timedelta(minutes=1), raw_details="invalid legacy JSON"),
        ])
        session.commit()
    page = _read(limit=1)
    assert page["total"] == 2
    assert page["data"][0]["details"] == {"ok": True}
