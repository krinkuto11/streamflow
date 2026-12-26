"""Only in-memory telemetry and settings. No live probes or external APIs."""
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from flask import Flask

from apps.api.telemetry_handlers import dashboard_results_response
from apps.automation.full_check import project
from apps.automation.profile_impact import profile_impact
from apps.telemetry.check_results import check_results


def _check(channel_id, streams, skipped=None):
    details = {"checked_streams": streams, "skipped_streams": skipped or []}
    return {"channel_id": channel_id, "channel_name": "Example", "steps": [
        {"step": "Assignment", "details": {"streams": [{"id": 20}]}},
        {"step": "Quality Check", "details": details},
    ]}


def _run(*channels):
    return SimpleNamespace(
        id=37, timestamp=datetime(2026, 1, 1), run_type="automation_run",
        raw_details=json.dumps({"periods": [{"channels": list(channels)}]}),
    )


def test_results_include_overlapping_detectors_and_exclude_cached_and_duplicate_rows():
    result = _run(_check(4, [
        {"stream_id": 1, "status": "completed", "silent_audio_detected": True},
        {"stream_id": 2, "status": "dead", "url": "https://hidden", "stream_name": "https://hidden"},
        {"stream_id": 3, "status": "blank", "freeze_detected": True, "silent_audio_detected": False},
        {"stream_id": 4, "status": "completed", "from_cache": True, "blank_detected": True},
        {"stream_id": 5, "status": "low_quality", "blank_detected": False, "freeze_detected": False},
    ], [{"id": 4}, {"id": 6}]), _check(9, [{"stream_id": 1, "status": "revived"}]))
    summary = check_results(result)
    assert summary["total"] == 7
    assert summary["counts"] == {"working": 2, "failed": 1, "quality": 2, "blank": 1,
                                 "freeze": 1, "silence": 1, "unchecked": 2}
    assert summary["unverified"] == {"blank": 5, "freeze": 5, "silence": 5}
    assert summary["items"] == []
    for key, count in summary["counts"].items():
        details = check_results(result, key)
        assert count == len(details["items"]) == details["matches"]
        assert all(key in row["outcomes"] for row in details["items"])
        assert "https://hidden" not in json.dumps(details)
    assert check_results(result, "unchecked_silence")["matches"] == 5


def test_checkpoint_preserves_probe_evidence_and_outcomes_without_arbitrary_fields():
    rows = [
        {"stream_id": 1, "status": "completed", "blank_detected": False, "visual_probe_incomplete": True},
        {"stream_id": 2, "status": "completed", "freeze_detected": False, "freeze_probe_ran": False},
        {"stream_id": 3, "status": "completed", "silent_audio_detected": False, "silent_audio_probe_ran": False},
        {"stream_id": 4, "status": "completed", "loop_detected": True},
        {"stream_id": 5, "status": "completed", "quality_reason": "missing_bitrate_after_recheck"},
        {"stream_id": 6, "status": "viewer_preempted", "blank_detected": True},
        {"stream_id": 7, "status": "completed", "silent_audio_detected": True,
         "silent_audio_confirmed": True, "silent_audio_action": "demote", "silent_audio_confirmation_count": 2},
        {"stream_id": 8, "status": "completed", "failed_quality_check": True},
    ]
    saved = project({"checked_streams": rows})["checked_streams"]
    assert saved == rows
    original, resumed = (_run(_check(4, entries)) for entries in (rows, saved))
    for category in (None, "working", "unchecked", "quality", "silence", "unchecked_blank", "unchecked_freeze"):
        assert check_results(original, category) == check_results(resumed, category)
    assert project({"quality_reason": "private text", "silent_audio_action": "https://hidden",
                    "silent_audio_probe_ran": 1, "visual_probe_incomplete": "secret"}) == {}


@pytest.mark.parametrize("kind", ["batch_stream_check", "single_channel_check"])
def test_manual_checks_use_the_matching_check_group(kind):
    run = _run()
    run.run_type = kind
    run.raw_subentries = json.dumps([
        {"group": group, "items": [{"channel_id": 7, "stats": {"stream_details": [
            {"id": 3, "status": "completed", "visual_probe_incomplete": True, "blank_detected": False},
            {"id": 4, "status": "viewer_preempted"},
        ]}}]} for group in ("check", "match")
    ])
    report = check_results(run)
    assert report["total"] == report["unverified"]["blank"] == 2
    assert report["counts"]["working"] == report["counts"]["unchecked"] == 1


def test_results_keep_id_when_another_run_finishes_and_filter_before_pagination():
    from apps.telemetry.telemetry_db import Run, get_session

    def add_run(streams):
        with get_session() as session:
            entry = Run(run_type="automation_run", raw_details=_run(_check(42, streams)).raw_details)
            session.add(entry)
            session.commit()
            return entry.id

    with Flask(__name__).app_context():
        first = add_run([{"stream_id": n, "status": "dead" if n % 2 else "completed"} for n in range(102)])
        assert dashboard_results_response(args={}).get_json()["run_id"] == first
        add_run([])
        report = dashboard_results_response(args={"run_id": first, "category": "failed", "page": 2}).get_json()
        assert report["run_id"] == first and report["matches"] == 51
        assert [row["stream_id"] for row in report["items"]] == [101]
        for bad in ({"category": "quality"}, {"run_id": -1}, {"page": 0}, {"category": "other"}):
            assert dashboard_results_response(args=bad)[1] == 400
        assert dashboard_results_response(args={"run_id": first + 100})[1] == 404


def test_impact_counts_channels_once_and_respects_assignment_overrides():
    channels = [{"id": n, "name": f"Test {n}", "channel_group_id": 10} for n in (1, 2, 3)]
    result = profile_impact("2", channels, [{"id": 11, "name": "Evening", "enabled": False}], {
        "group_assignments": {"10": "2"},
        "channel_assignments": {"2": "1", "3": "1"},
        "group_epg_scheduled_assignments": {"10": "2"},
        "channel_epg_scheduled_assignments": {"2": "1", "3": "1"},
        "group_period_assignments": {"10": {"11": "2"}},
        "channel_period_assignments": {"2": {"11": "1"}, "3": {"11": "2"}},
    })
    assert result["total"] == 2
    assert [row["id"] for row in result["channels"]] == [1, 3]
    assert len(result["channels"][0]["assignments"]) == 3
    assert result["channels"][1]["assignments"] == [
        {"kind": "Period", "source": "channel", "period_id": "11", "name": "Evening", "enabled": False}]


def test_profile_copy_cannot_replace_generated_identity():
    from apps.automation.automation_config_manager import get_automation_config_manager
    manager = get_automation_config_manager()
    original = manager.create_profile({"name": "Existing"})
    copied = manager.create_profile({"name": "Duplicate", "id": original})
    assert copied and copied != original
    assert manager.get_profile(copied)["id"] == copied
