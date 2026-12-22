import json
from datetime import datetime, timedelta, timezone

import pytest

from apps.database import connection
from apps.database.models import Run, Stream, StreamTelemetry
from apps.telemetry.last_quality_stats import get_last_quality_stats


def _add_run(session, *, timestamp, run_type="automation_full_run"):
    run = Run(
        timestamp=timestamp,
        duration_seconds=10.0,
        total_channels=1,
        total_streams=1,
        run_type=run_type,
    )
    session.add(run)
    session.flush()
    return run


def _add_stream(session, stream_id=683989, *, is_stale=False):
    stream = Stream(
        id=stream_id,
        name=f"Stream {stream_id}",
        url=f"http://example.test/{stream_id}.m3u8",
        m3u_account_id=21,
        is_stale=is_stale,
    )
    session.add(stream)
    return stream


def test_last_quality_stats_reports_never_measured_without_probe():
    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload == {
        "stream_id": 683989,
        "measured": False,
        "recheck_required": True,
        "reason": "never_measured",
    }


def test_last_quality_stats_returns_latest_reusable_measurement():
    session = connection.get_session()
    try:
        _add_stream(session)
        old_run = _add_run(session, timestamp=datetime(2026, 6, 7, 10, 0, tzinfo=timezone.utc))
        new_run = _add_run(session, timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc))
        session.add_all(
            [
                StreamTelemetry(
                    run_id=old_run.id,
                    channel_id=1914,
                    provider_id=21,
                    stream_id=683989,
                    bitrate_kbps=8000,
                    resolution_width=1920,
                    resolution_height=1080,
                    fps=25.0,
                    codec="h264",
                    is_hdr=False,
                ),
                StreamTelemetry(
                    run_id=new_run.id,
                    channel_id=1914,
                    provider_id=21,
                    stream_id=683989,
                    bitrate_kbps=14645,
                    resolution_width=3840,
                    resolution_height=2160,
                    fps=50.0,
                    codec="hevc",
                    audio_codec="aac",
                    is_hdr=True,
                ),
            ]
        )
        session.commit()
        new_run_id = new_run.id
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is True
    assert payload["recheck_required"] is False
    assert payload["last_run_id"] == new_run_id
    assert payload["run_type"] == "automation_full_run"
    assert payload["channel_id"] == 1914
    assert payload["provider_id"] == 21
    assert payload["resolution"] == "3840x2160"
    assert payload["width"] == 3840
    assert payload["height"] == 2160
    assert payload["fps"] == 50.0
    assert payload["codec"] == "hevc"
    assert payload["audio_codec"] == "aac"
    assert payload["bitrate_kbps"] == 14645
    assert payload["hdr"] is True
    assert payload["status"] == "completed"
    assert payload["quality_reason"] == "none"
    assert payload["source"] == "stream_telemetry"
    assert payload["stale"] is False


@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize("flags", [{"from_cache": True}, {"provider_limit_skipped": True}])
def test_skipped_streams_keep_the_last_real_measurement_and_timestamp(monkeypatch, generic, flags):
    from apps.telemetry import telemetry_db

    monkeypatch.setattr(telemetry_db, "get_session", connection.get_session)
    monkeypatch.setattr("apps.udi.get_udi_manager", lambda: None)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    measured = now - timedelta(hours=3)
    source = {"stream_id": 41, "status": "completed", "resolution": "1920x1080",
              "fps": 25, "video_codec": "h264", "bitrate": 4000}

    def save(row, timestamp):
        if generic:
            group = {"group": "check", "items": [{"channel_id": 1, "stats": {"stream_details": [row]}}]}
            telemetry_db.save_generic_telemetry("batch_stream_check", {}, [group], timestamp.isoformat())
        else:
            step = {"step": "Quality Check", "details": {"checked_streams": [row]}}
            details = {"periods": [{"channels": [{"channel_id": 1, "steps": [step]}]}]}
            telemetry_db.save_automation_run_telemetry("automation_run", details, timestamp=timestamp.isoformat())

    save(source, measured)
    original = get_last_quality_stats(41, stale_after_hours=1)
    assert original["measured"] and original["stale"]
    assert original["measured_at"] == measured.isoformat().replace("+00:00", "Z")
    save({**source, **flags, "bitrate": 9000}, now)
    assert get_last_quality_stats(41, stale_after_hours=1) == original
    with connection.get_session() as session:
        assert session.query(StreamTelemetry).count() == 1
        assert session.query(Run).count() == 2
        latest = session.query(Run).order_by(Run.timestamp.desc()).first()
        assert next(iter(flags)) in (latest.raw_subentries if generic else latest.raw_details)


def test_shared_stream_uses_the_measured_channel_status_in_a_mixed_run():
    with connection.get_session() as session:
        run = _add_run(session, timestamp=datetime.now(timezone.utc))
        run.raw_details = json.dumps({"periods": [{"channels": [
            {"skipped_streams": [{"id": 41, "skip_reason": "active_viewer_protected",
                                  "status": "active_viewer_protected"}]},
            {"checked_streams": [{"stream_id": 41, "from_cache": True, "status": "freeze"}]},
            {"checked_streams": [{"stream_id": 41, "status": "completed"}]},
        ]}]})
        session.add(StreamTelemetry(run_id=run.id, channel_id=3, stream_id=41, bitrate_kbps=4000,
                                    resolution_width=1920, resolution_height=1080, fps=25, codec="h264"))
        session.commit()
    result = get_last_quality_stats(41)
    assert result["measured"] and result["status"] == "completed"


def test_last_quality_stats_latest_unusable_result_requires_recheck():
    session = connection.get_session()
    try:
        _add_stream(session)
        old_run = _add_run(session, timestamp=datetime(2026, 6, 7, 10, 0, tzinfo=timezone.utc))
        new_run = _add_run(
            session,
            timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc),
            run_type="single_channel_check",
        )
        new_run.raw_details = (
            '{"stream_details":[{"stream_id":683989,"status":"freeze",'
            '"quality_reason_detail":"freeze_detected"}]}'
        )
        session.add_all(
            [
                StreamTelemetry(
                    run_id=old_run.id,
                    channel_id=1914,
                    provider_id=21,
                    stream_id=683989,
                    bitrate_kbps=14645,
                    resolution_width=3840,
                    resolution_height=2160,
                    fps=50.0,
                    codec="hevc",
                    is_dead=False,
                ),
                StreamTelemetry(
                    run_id=new_run.id,
                    channel_id=1914,
                    provider_id=21,
                    stream_id=683989,
                    is_dead=True,
                ),
            ]
        )
        session.commit()
        new_run_id = new_run.id
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is False
    assert payload["recheck_required"] is True
    assert payload["reason"] == "last_result_not_reusable"
    assert payload["last_run_id"] == new_run_id
    assert payload["last_status"] == "freeze"
    assert payload["quality_reason"] == "freeze_detected"


def test_last_quality_stats_rejects_zero_resolution():
    session = connection.get_session()
    try:
        _add_stream(session)
        run = _add_run(session, timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc))
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                resolution_width=0,
                resolution_height=0,
                fps=50.0,
                codec="hevc",
            )
        )
        session.commit()
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is False
    assert payload["recheck_required"] is True
    assert payload["reason"] == "last_result_not_reusable"
    assert payload["last_status"] == "0x0"


def test_last_quality_stats_missing_bitrate_requires_recheck_without_dead_reason():
    session = connection.get_session()
    try:
        _add_stream(session)
        run = _add_run(session, timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc))
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                bitrate_kbps=None,
                resolution_width=3840,
                resolution_height=2160,
                fps=50.0,
                codec="hevc",
                is_dead=False,
            )
        )
        session.commit()
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is False
    assert payload["recheck_required"] is True
    assert payload["reason"] == "missing_bitrate"
    assert payload["last_status"] == "incomplete_bitrate"
    assert payload["quality_reason"] == "none"


def test_last_quality_stats_does_not_reuse_preserved_bitrate_after_failed_recheck():
    session = connection.get_session()
    try:
        _add_stream(session)
        run = _add_run(session, timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc))
        run.raw_details = (
            '{"stream_details":[{"stream_id":683989,"status":"incomplete_bitrate",'
            '"quality_reason_detail":"missing_bitrate_after_recheck",'
            '"measurement_incomplete":true,'
            '"measurement_incomplete_reason":"missing_bitrate_after_recheck",'
            '"bitrate_recheck_required":true,'
            '"bitrate_recheck_attempted":true,'
            '"bitrate_recheck_outcome":"unavailable"}]}'
        )
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                # Historical ranking evidence preserved in telemetry must not
                # become the current result after an explicit failed recheck.
                bitrate_kbps=14645,
                resolution_width=3840,
                resolution_height=2160,
                fps=50.0,
                codec="hevc",
                is_dead=False,
            )
        )
        session.commit()
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is False
    assert payload["recheck_required"] is True
    assert payload["reason"] == "missing_bitrate_after_recheck"
    assert payload["last_status"] == "incomplete_bitrate"
    assert payload["quality_reason"] == "missing_bitrate_after_recheck"


def test_last_quality_stats_reuses_valid_bitrate_after_visual_probe_timeout():
    session = connection.get_session()
    try:
        _add_stream(session)
        run = _add_run(
            session,
            timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc),
        )
        run.raw_details = (
            '{"stream_details":[{"stream_id":683989,"status":"completed",'
            '"measurement_incomplete":true,'
            '"measurement_incomplete_reason":"visual_probe_timeout"}]}'
        )
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                bitrate_kbps=12000,
                resolution_width=3840,
                resolution_height=2160,
                fps=50.0,
                codec="hevc",
                is_dead=False,
            )
        )
        session.commit()
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is True
    assert payload["recheck_required"] is False
    assert payload["bitrate_kbps"] == 12000
    assert payload["status"] == "completed"


def test_last_quality_stats_marks_current_stream_stale():
    session = connection.get_session()
    try:
        _add_stream(session, is_stale=True)
        run = _add_run(session, timestamp=datetime(2026, 6, 7, 12, 0, tzinfo=timezone.utc))
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                bitrate_kbps=12000,
                resolution_width=3840,
                resolution_height=2160,
                fps=50.0,
                codec="hevc",
            )
        )
        session.commit()
    finally:
        session.close()

    payload = get_last_quality_stats(683989, session_factory=connection.get_session)

    assert payload["measured"] is True
    assert payload["stale"] is True


def test_last_quality_stats_route_does_not_touch_stream_checker(monkeypatch):
    import apps.api.web_api as web_api

    session = connection.get_session()
    try:
        _add_stream(session)
        run = _add_run(session, timestamp=datetime.now(timezone.utc) - timedelta(minutes=5))
        session.add(
            StreamTelemetry(
                run_id=run.id,
                channel_id=1914,
                provider_id=21,
                stream_id=683989,
                bitrate_kbps=5000,
                resolution_width=1920,
                resolution_height=1080,
                fps=25.0,
                codec="h264",
            )
        )
        session.commit()
    finally:
        session.close()

    def fail_if_called():
        raise AssertionError("last-quality-stats must not probe or touch StreamChecker")

    monkeypatch.setattr(web_api, "get_stream_checker_service", fail_if_called)

    with web_api.app.test_client() as client:
        response = client.get("/api/stream-checker/streams/683989/last-quality-stats")

    assert response.status_code == 200
    assert response.get_json()["measured"] is True
