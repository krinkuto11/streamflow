"""Audio requirements must follow the selected profile, including cached candidates."""

import json
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock

import pytest

from apps.stream import stream_checker_service as checker
from tests.test_concurrent_limiter_integration import (
    _configure_bitrate_runtime_service,
    _make_bitrate_runtime_udi,
)
from tests.test_preflight_stream_reuse import evidence, measured


@pytest.fixture
def cached_channel(monkeypatch):
    # A previous audio-required check stored a failure next to a stale codec.
    # The same cached data must be reclassified without changing the tracker.
    stats = dict(resolution="1920x1080", source_fps=50, ffmpeg_output_bitrate=7000,
                 video_codec="h264", audio_codec="aac", quality_reason="low_quality",
                 quality_reason_detail="no_audio_track")
    streams = [
        dict(id=1, name="HD", url="http://provider.invalid/1", m3u_account=1,
             stream_stats=stats),
        dict(id=2, name="SD", url="http://provider.invalid/2", m3u_account=1,
             stream_stats=dict(resolution="720x480", source_fps=25, ffmpeg_output_bitrate=2000,
                               video_codec="h264", audio_codec="aac", audio_stream_present=True)),
    ]
    udi = _make_bitrate_runtime_udi(77, streams)
    profiles = {key: {"id": key, "name": key, "stream_checking": {
        "enabled": True, "grace_period": True, "remove_dead_streams": False,
        "require_audio_track": key == "tv",
    }} for key in ("tv", "optional")}
    automation = Mock()
    automation.get_profile.side_effect = profiles.get
    write = Mock(return_value=True)
    stats_write = Mock(return_value=(2, 0))
    scheduler = Mock()
    monkeypatch.setattr(checker, "get_udi_manager", lambda: udi)
    monkeypatch.setattr(checker, "get_automation_config_manager", lambda: automation)
    monkeypatch.setattr(checker, "fetch_channel_streams", lambda _: streams)
    monkeypatch.setattr(checker, "get_session_manager", lambda: Mock(
        is_channel_in_active_session=Mock(return_value=False)))
    monkeypatch.setattr(checker, "update_channel_streams", write)
    monkeypatch.setattr(checker, "batch_update_stream_stats", stats_write)
    monkeypatch.setattr("apps.stream.concurrent_stream_limiter.get_smart_scheduler", lambda **kw: scheduler)
    service = checker.StreamCheckerService()
    _configure_bitrate_runtime_service(service, {"channels": {"77": {
        "checked_stream_ids": [1, 2], "last_check": datetime.now().isoformat(),
    }}})
    service._require_quality_check_connectivity = Mock(return_value=None)
    service._check_channel_limits = Mock(return_value=None)
    service._get_active_viewer_protected_stream_ids = Mock(return_value=set())
    return service, streams, scheduler, write, stats_write


@pytest.mark.integration
@pytest.mark.parametrize("sequential", [False, True])
@pytest.mark.parametrize("present", [False, True, None, "legacy", "unknown_stats"])
def test_cached_audio_ranking_uses_selected_profile(cached_channel, sequential, present):
    service, streams, scheduler, write, stats_write = cached_channel
    stats = streams[0]["stream_stats"]
    if present != "legacy":
        stats["audio_stream_present"] = present
    if sequential:
        stats["codec"] = stats.pop("video_codec")
        streams[0]["stream_stats"] = json.dumps(stats)
    if present == "unknown_stats":
        streams[0]["stream_stats"] = "null"
    original = deepcopy(streams)
    run = service._check_channel_sequential if sequential else service._check_channel_concurrent
    for selected in ("tv", "optional"):
        result = run(77, forced_profile_id=selected, force_check_override=False)
        assert not result.get("error"), result
        failed = selected == "tv" and present is False
        write.assert_called_once()
        assert write.call_args.args[1] == ([2, 1] if failed or present == "unknown_stats" else [1, 2])
        write.reset_mock()
        rows = {item["stream_id"]: item for item in result["checked_streams"]}
        if present != "unknown_stats":
            assert (rows[1]["score"] == 0) is failed
        assert rows[1].get("quality_reason_detail") == ("no_audio_track" if failed else None)
        assert result["good_streams_count"] == (1 if failed else 2)

    scheduler.check_streams_with_limits.assert_not_called()
    service.dead_streams_tracker.mark_as_dead.assert_not_called()
    service.dead_streams_tracker.mark_as_alive.assert_not_called()
    stats_write.assert_not_called()
    assert streams == original


@pytest.mark.integration
def test_mixed_check_uses_cached_audio_without_writing_it_back(cached_channel):
    service, streams, scheduler, write, stats_write = cached_channel
    streams[0]["stream_stats"]["audio_stream_present"] = False
    scheduler.check_streams_with_limits.return_value = [dict(
        stream_id=2, stream_name="SD", stream_url=streams[1]["url"],
        resolution="720x480", fps=25, bitrate_kbps=2000,
        video_codec="h264", audio_codec="aac", audio_stream_present=True)]
    result = service._check_channel_concurrent(
        77, forced_profile_id="tv", target_stream_ids=[2], force_check_override=False,
    )
    assert not result.get("error"), result
    assert write.call_args.args[1] == [2, 1]
    sent = {item["stream_id"]: item["stream_stats"] for item in stats_write.call_args.args[0]}
    assert sent[2]["audio_stream_present"] is True
    assert "audio_stream_present" not in sent[1]
    assert "audio_codec" not in sent[1]
    service.dead_streams_tracker.mark_as_dead.assert_not_called()


@pytest.mark.parametrize("present", [False, None, "legacy"])
def test_preflight_requires_confirmed_audio_for_reuse_even_with_stale_codec(evidence, present):
    evidence["profile"]["stream_checking"]["require_audio_track"] = True
    facts = {} if present == "legacy" else {"audio_stream_present": present}
    prepare = evidence["prepare"]
    # Neither a partial measurement nor an old aac codec proves that audio is present.
    prepare().finish([measured(**facts)], {1}, set())
    stats = evidence["streams"][0]["stream_stats"]
    stats["audio_stream_present"] = True
    assert prepare().target_ids == [1]
    prepare().finish([measured(audio_stream_present=True)], {1}, set())
    assert prepare().target_ids == []
    evidence["streams"][0]["stream_stats"] = measured(**facts)
    assert prepare().target_ids == [1]


def test_preflight_default_off_keeps_existing_success_evidence(evidence):
    prepare = evidence["prepare"]
    prepare().finish([measured()], {1}, set())
    assert prepare().target_ids == []
    checking = evidence["profile"]["stream_checking"]
    checking["require_audio_track"] = False
    assert prepare().target_ids == []
    checking["require_audio_track"] = True
    assert prepare().target_ids == [1]
