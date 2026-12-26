"""The filter applies to the whole time range before the result is paged."""
import json
from datetime import datetime, timedelta

import pytest
from flask import Flask
from werkzeug.datastructures import MultiDict

from apps.api.telemetry_handlers import get_changelog_response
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
