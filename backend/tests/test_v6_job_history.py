import json
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from flask import Flask
from werkzeug.datastructures import MultiDict

from apps.api.telemetry_handlers import export_changelog_run_response, get_changelog_response
from apps.database.models import ChannelHealth, Run, StreamTelemetry
from apps.telemetry.run_classification import classify_run_metadata
from apps.telemetry.telemetry_db import _cleanup_old_telemetry, get_session, save_generic_telemetry


def test_classify_single_channel_metadata():
    metadata = classify_run_metadata(
        "single_channel_check",
        {
            "channel_id": 123,
            "success": True,
            "run_id": "single-123",
        },
    )

    assert metadata == {
        "job_category": "single_channel",
        "job_outcome": "completed",
        "job_subject_ref": "channel:123",
        "job_correlation_id": "single-123",
    }


def test_classify_degraded_provider_refresh():
    metadata = classify_run_metadata(
        "playlist_refresh",
        {
            "provider_id": 7,
            "failed_refresh_requests": 1,
        },
    )

    assert metadata["job_category"] == "provider_refresh"
    assert metadata["job_outcome"] == "completed_degraded"
    assert metadata["job_subject_ref"] == "provider:7"


def test_successful_refresh_with_failed_requests_is_degraded():
    metadata = classify_run_metadata(
        "playlist_refresh",
        {
            "success": True,
            "failed_refresh_requests": 1,
        },
    )

    assert metadata["job_outcome"] == "completed_degraded"


def test_save_generic_telemetry_persists_v6_job_fields():
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 456,
            "total_streams": 5,
            "dead_streams": 1,
            "success": True,
            "run_id": "single-456",
        },
        subentries=[{"group": "check", "items": []}],
    )

    session = get_session()
    try:
        run = session.query(Run).one()
        assert run.run_type == "single_channel_check"
        assert run.job_category == "single_channel"
        assert run.job_outcome == "completed"
        assert run.job_subject_ref == "channel:456"
        assert run.job_correlation_id == "single-456"
    finally:
        session.close()


def test_generic_telemetry_uses_recorded_ids_without_looking_up_current_names():
    udi = Mock()
    udi.get_m3u_accounts.return_value = [
        {"id": 7, "name": "Provider Seven"},
        {"id": 8, "name": "Provider Eight"},
    ]
    with patch("apps.udi.get_udi_manager", return_value=udi):
        save_generic_telemetry(
            "single_channel_check",
            {"channel_id": 456, "success": True},
            subentries=[{
                "group": "check",
                "items": [{
                    "channel_id": 456,
                    "channel_name": "Provider snapshot fixture",
                    "stats": {
                        "total_streams": 3,
                        "dead_streams": 0,
                        "stream_details": [
                            {"stream_id": 71, "m3u_account": "Former name", "m3u_account_id": 7},
                            {"stream_id": 72, "m3u_account": "Provider Seven"},
                            {"stream_id": 81, "m3u_account": 8},
                        ],
                    },
                }],
            }],
        )

    udi.get_m3u_accounts.assert_not_called()
    session = get_session()
    try:
        run = session.query(Run).one()
        health = session.query(ChannelHealth).one()
        rows = session.query(StreamTelemetry).order_by(StreamTelemetry.stream_id).all()
        assert health.run_id == run.id
        # A current display name alone cannot identify the account in a historical report.
        assert [(row.stream_id, row.provider_id) for row in rows] == [(71, 7), (72, None), (81, 8)]
    finally:
        session.close()


def test_telemetry_cleanup_prunes_runs_older_than_retention_with_children():
    session = get_session()
    try:
        old_run = Run(
            timestamp=datetime.utcnow() - timedelta(days=8),
            run_type="automation_run",
        )
        recent_run = Run(
            timestamp=datetime.utcnow() - timedelta(days=1),
            run_type="automation_run",
        )
        session.add_all([old_run, recent_run])
        session.flush()
        old_run_id = old_run.id
        recent_run_id = recent_run.id
        session.add(ChannelHealth(run_id=old_run_id, channel_id=10, channel_name="Old"))
        session.add(StreamTelemetry(run_id=old_run_id, channel_id=10, stream_id=99, is_dead=False))
        session.commit()
    finally:
        session.close()

    assert _cleanup_old_telemetry(days=7) == 1

    session = get_session()
    try:
        assert session.query(Run).filter(Run.id == old_run_id).first() is None
        assert session.query(Run).filter(Run.id == recent_run_id).first() is not None
        assert session.query(ChannelHealth).filter(ChannelHealth.run_id == old_run_id).count() == 0
        assert session.query(StreamTelemetry).filter(StreamTelemetry.run_id == old_run_id).count() == 0
    finally:
        session.close()


def test_changelog_response_filters_by_v6_job_category():
    save_generic_telemetry(
        "single_channel_check",
        {"channel_id": 1, "success": True},
        subentries=[{"group": "check", "items": []}],
    )
    save_generic_telemetry(
        "playlist_refresh",
        {"provider_id": 2, "failed_refresh_requests": 1},
    )

    app = Flask(__name__)
    with app.app_context():
        response = get_changelog_response(
            request_args=MultiDict({"days": "7", "job_category": "provider_refresh"})
        )

    payload = response.get_json()
    assert payload["total"] == 1
    assert payload["data"][0]["action"] == "playlist_refresh"
    assert payload["data"][0]["job_category"] == "provider_refresh"
    assert payload["data"][0]["job_outcome"] == "completed_degraded"
    assert payload["data"][0]["job_subject_ref"] == "provider:2"
    assert payload["data"][0]["id"] is not None


def test_changelog_run_export_is_scoped_to_single_run():
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 10,
            "channel_name": "Fixture A",
            "success": True,
            "checked_streams": [
                {
                    "stream_id": 100,
                    "stream_name": "Good Stream",
                    "status": "completed",
                    "resolution": "1920x1080",
                }
            ],
            "skipped_streams": [
                {
                    "stream_id": 101,
                    "stream_name": "Watched Stream",
                    "skip_reason": "active_viewer_protected",
                }
            ],
        },
    )
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 20,
            "channel_name": "Fixture B",
            "success": True,
            "checked_streams": [{"stream_id": 200, "stream_name": "Other Run"}],
        },
    )

    session = get_session()
    try:
        run = session.query(Run).filter(Run.job_subject_ref == "channel:10").one()
        run_id = run.id
    finally:
        session.close()

    app = Flask(__name__)
    with app.app_context():
        response = export_changelog_run_response(
            run_id=run_id,
            request_args=MultiDict({"format": "json", "include_url": "false"}),
        )

    payload = response.get_json()
    assert payload["total_stream_rows"] == 2
    assert {row["stream_id"] for row in payload["streams"]} == {100, 101}
    skipped = next(row for row in payload["streams"] if row["stream_id"] == 101)
    assert skipped["bucket"] == "skipped"
    assert skipped["reason"] == "active_viewer_protected"


def test_changelog_run_json_export_includes_sanitized_v7_run_snapshot():
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 11,
            "channel_name": "Fixture Snapshot",
            "success": True,
            "run_snapshot": {
                "schema_version": 1,
                "run_id": "v7-export-1",
                "run_mode": "single_channel_check",
                "start_source": "manual",
                "started_at": "2026-06-13T13:00:00",
                "completed_at": "2026-06-13T13:01:00",
                "duration_seconds": 60,
                "streamflow_version": "test-version",
                "streamflow_commit": None,
                "channel_id": 11,
                "channel_name": "Fixture Snapshot",
                "forced_profile_id": None,
                "effective_profiles": [
                    {
                        "profile_id": "profile-a",
                        "profile_name": "V7 Export Profile",
                        "stream_url": "http://snapshot-secret.example/live",
                    }
                ],
                "quality_rules": [
                    {
                        "profile_id": "profile-a",
                        "enabled": True,
                        "stream_limit": 4,
                    }
                ],
                "capacity_profile_context": {
                    "type": "provider_account_profiles",
                    "provider_url": "http://snapshot-secret.example/provider",
                },
                "feature_flags": {
                    "stream_checking_enabled": True,
                    "api_key": "snapshot-secret-api-key",
                },
                "dispatcharr_status": {
                    "network_ready": True,
                    "stale_status": {
                        "status": "stale_risk",
                        "read_only": True,
                        "stale_status_suspected": True,
                        "stale_suspected_count": 1,
                        "m3u_status_counts": {"fetching": 1},
                        "external_checks": {"celery": "unknown", "redis": "unknown", "postgres": "unknown"},
                        "actions": {
                            "dispatcharr_mutated": False,
                            "dispatcharr_restart_attempted": False,
                            "repair_requires_operator_approval": True,
                        },
                    },
                    "base_url": "http://snapshot-secret.example/dispatcharr",
                    "headers": {"Authorization": "Bearer snapshot-secret-token"},
                },
                "stale_warnings": [
                    {
                        "type": "dispatcharr_status_risk",
                        "label": "Dispatcharr Provider Sync",
                        "count": 1,
                        "read_only": True,
                    }
                ],
                "teamarr_status": {"preflight_context": False},
                "m3u_refresh": {
                    "scope": "none",
                    "account_count": 0,
                    "url": "http://snapshot-secret.example/m3u",
                },
                "result_summary": {
                    "total_streams": 2,
                    "dead_streams": 1,
                    "stream_details": [{"stream_url": "http://snapshot-secret.example/raw"}],
                },
                "credentials": {"password": "snapshot-secret-password"},
                "raw_details": {"stream_url": "http://snapshot-secret.example/raw-details"},
                "logs": ["snapshot-secret-log"],
                "limits": {"max_bytes": 51200},
                "snapshot_size_bytes": 2048,
                "snapshot_truncated": False,
            },
            "checked_streams": [
                {
                    "stream_id": 110,
                    "stream_name": "Snapshot Export Stream",
                    "status": "completed",
                    "url": "http://row-secret.example/live",
                }
            ],
        },
    )

    session = get_session()
    try:
        run = session.query(Run).filter(Run.job_subject_ref == "channel:11").one()
        run_id = run.id
    finally:
        session.close()

    app = Flask(__name__)
    with app.app_context():
        response = export_changelog_run_response(
            run_id=run_id,
            request_args=MultiDict({"format": "json", "include_url": "false"}),
        )

    payload = response.get_json()
    snapshot = payload["run_snapshot"]
    snapshot_json = json.dumps(snapshot)

    assert payload["total_stream_rows"] == 1
    assert "url" not in payload["fields"]
    assert "url" not in payload["streams"][0]
    assert snapshot["run_id"] == "v7-export-1"
    assert snapshot["run_mode"] == "single_channel_check"
    assert snapshot["forced_profile_id"] is None
    assert snapshot["effective_profiles"][0]["profile_name"] == "V7 Export Profile"
    assert snapshot["result_summary"]["total_streams"] == 2
    assert snapshot["result_summary"]["dead_streams"] == 1
    assert snapshot["stale_warnings"][0]["type"] == "dispatcharr_status_risk"
    assert snapshot["dispatcharr_status"]["stale_status"]["stale_suspected_count"] == 1
    assert snapshot["limits"]["max_bytes"] == 51200
    assert "snapshot-secret" not in snapshot_json
    assert "stream_url" not in snapshot_json
    assert "provider_url" not in snapshot_json
    assert "credentials" not in snapshot_json
    assert "raw_details" not in snapshot_json
    assert "stream_details" not in snapshot_json


def test_changelog_run_export_dead_scope_enriches_reasons_and_profiles():
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 30,
            "channel_name": "Fixture C",
            "success": True,
            "profile_id": "7",
            "profile_name": "Teamarr Event Preflight",
            "stream_details": [
                {
                    "stream_id": 300,
                    "stream_name": "Good Stream",
                    "status": "completed",
                    "resolution": "1920x1080",
                    "fps": 50,
                    "bitrate": "6000 kbps",
                    "score": 0.91,
                },
                {
                    "stream_id": 301,
                    "stream_name": "Blank Stream",
                    "status": "blank",
                    "quality_reason": "blank",
                    "blank_detected": True,
                    "m3u_account": "Provider One",
                },
                {
                    "stream_id": 302,
                    "stream_name": "Zero Metrics Stream",
                    "resolution": "0x0",
                    "fps": "N/A",
                    "bitrate": "N/A",
                    "score": 0,
                    "m3u_account": "Provider One",
                },
                {
                    "stream_id": 303,
                    "stream_name": "Protected Viewer Stream",
                    "status": "viewer_preempted",
                    "reason": "viewer_preempted",
                    "resolution": "1920x1080",
                    "fps": 50,
                    "bitrate": "6000 kbps",
                },
                {
                    "stream_id": 304,
                    "stream_name": "Legacy Freeze Stream",
                    "freeze_detected": True,
                    "resolution": "1920x1080",
                    "fps": 50,
                    "bitrate": "6000 kbps",
                    "score": 0.2,
                },
            ],
        },
    )

    session = get_session()
    try:
        run = session.query(Run).filter(Run.job_subject_ref == "channel:30").one()
        run_id = run.id
    finally:
        session.close()

    app = Flask(__name__)
    with app.app_context():
        response = export_changelog_run_response(
            run_id=run_id,
            request_args=MultiDict({"format": "json", "scope": "dead", "include_url": "false"}),
        )

    payload = response.get_json()
    assert payload["scope"] == "dead"
    assert payload["total_stream_rows"] == 3
    assert "profile_id" in payload["fields"]
    assert "profile_name" in payload["fields"]

    rows = {row["stream_id"]: row for row in payload["streams"]}
    assert set(rows) == {301, 302, 304}
    assert rows[301]["profile_id"] == "7"
    assert rows[301]["profile_name"] == "Teamarr Event Preflight"
    assert rows[301]["provider_id"] is None
    assert rows[301]["provider_name"] == "Provider One"
    assert rows[301]["reason"] == "blank"
    assert rows[302]["status"] == "low_quality"
    assert rows[302]["reason"] == "low_quality"
    assert rows[302]["reason_detail"] == "inferred_from_run_metrics"
    assert rows[304]["status"] == "freeze"
    assert rows[304]["reason"] == "freeze"


def test_changelog_run_export_enriches_provider_fields_from_current_udi_reference():
    save_generic_telemetry(
        "single_channel_check",
        {
            "channel_id": 31,
            "channel_name": "Fixture Provider Enrichment",
            "success": True,
            "stream_details": [
                {
                    "stream_id": 701,
                    "stream_name": "Name Only Provider",
                    "status": "completed",
                    "m3u_account": "Provider One",
                },
                {
                    "stream_id": 702,
                    "stream_name": "ID Only Provider",
                    "status": "completed",
                    "m3u_account": 8,
                },
                {
                    "stream_id": 703,
                    "stream_name": "Stream Context Provider",
                    "status": "completed",
                },
            ],
        },
    )

    session = get_session()
    try:
        run = session.query(Run).filter(Run.job_subject_ref == "channel:31").one()
        run_id = run.id
    finally:
        session.close()

    provider_refs = {
        "streams": {
            703: {"provider_id": 9, "provider_name": "Provider Three"},
        },
        "account_names_by_id": {
            "7": "Provider One",
            "8": "Provider Two",
            "9": "Provider Three",
        },
        "account_ids_by_name": {
            "provider one": 7,
            "provider two": 8,
            "provider three": 9,
        },
    }

    app = Flask(__name__)
    with app.app_context(), patch(
        "apps.api.telemetry_handlers._provider_reference_context",
        return_value=provider_refs,
    ):
        response = export_changelog_run_response(
            run_id=run_id,
            request_args=MultiDict({"format": "json", "include_url": "false"}),
        )

    payload = response.get_json()
    rows = {row["stream_id"]: row for row in payload["streams"]}

    assert rows[701]["provider_id"] == 7
    assert rows[701]["provider_name"] == "Provider One"
    assert rows[702]["provider_id"] == 8
    assert rows[702]["provider_name"] == "Provider Two"
    assert rows[703]["provider_id"] == 9
    assert rows[703]["provider_name"] == "Provider Three"
