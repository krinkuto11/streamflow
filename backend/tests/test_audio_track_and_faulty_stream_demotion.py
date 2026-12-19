"""Tests for the optional "require an audio track" check and the Shadow Monitor's
optional "move faulty stream down" behaviour."""

import json
from unittest.mock import Mock, patch

import pytest

from apps.api.schemas import AutomationProfileCreateSchema
from apps.core import api_utils
from apps.core.stream_stats_utils import is_stream_dead
from apps.stream import shadow_blank_monitor_service as shadow_module
from apps.stream import stream_check_utils
from apps.stream.shadow_blank_monitor_service import normalize_config
from apps.stream.stream_check_utils import get_stream_info_and_bitrate
from apps.stream.stream_checker_service import StreamCheckerService

from tests.test_shadow_blank_monitor_service import FakeUdi, active_status, make_service


def _stream(video_codec="h264", audio_codec="aac", audio_stream_present=True):
    stats = {
        "resolution": "1920x1080",
        "ffmpeg_output_bitrate": 5300,
        "source_fps": 59.94,
        "video_codec": video_codec,
        "audio_codec": audio_codec,
    }
    if audio_stream_present is not ...:
        stats["audio_stream_present"] = audio_stream_present
    return {"stream_stats": stats}


VIDEO_ONLY = dict(audio_codec="N/A", audio_stream_present=False)
REQUIRE = {"require_audio_track": True}


# --- require_audio_track: classification -----------------------------------


def test_video_without_audio_is_low_quality_when_required():
    result = is_stream_dead(_stream(**VIDEO_ONLY), REQUIRE)

    assert result == (True, "low_quality")
    assert result.reason_detail == "no_audio_track"
    assert result.details == {"video_codec": "h264"}


def test_fresh_analysis_fields_on_the_stream_are_used():
    analyzed = {
        "resolution": "1920x1080",
        "bitrate_kbps": 5300,
        "video_codec": "h264",
        "audio_codec": "N/A",
        "audio_stream_present": False,
    }

    assert is_stream_dead(analyzed, REQUIRE) == (True, "low_quality")


def test_video_without_audio_is_not_dead_by_default():
    for config in ({}, None, {"require_audio_track": False}):
        assert is_stream_dead(_stream(**VIDEO_ONLY), config) == (False, "none")


def test_stream_with_audio_passes_when_required():
    assert is_stream_dead(_stream(), REQUIRE) == (False, "none")


def test_unrecognised_audio_codec_still_counts_as_audio():
    stream = _stream(audio_codec="N/A", audio_stream_present=True)

    assert is_stream_dead(stream, REQUIRE) == (False, "none")


@pytest.mark.parametrize("present", [None, ...])
def test_unknown_audio_presence_is_never_flagged(present):
    # Older stats (no field) and failed probes (None) are unknown, not silent,
    # even though their codec reads "N/A".
    stream = _stream(audio_codec="N/A", audio_stream_present=present)

    assert is_stream_dead(stream, REQUIRE) == (False, "none")


def test_audio_only_radio_stream_is_not_flagged():
    radio = {"stream_stats": {
        "video_codec": "N/A", "audio_codec": "aac", "audio_stream_present": True,
        "ffmpeg_output_bitrate": 128,
    }}
    no_media = {"stream_stats": {
        "video_codec": "N/A", "audio_codec": "N/A", "audio_stream_present": False,
        "ffmpeg_output_bitrate": 128,
    }}

    assert is_stream_dead(radio, REQUIRE) == (False, "none")
    assert is_stream_dead(no_media, REQUIRE) == (False, "none")


def test_offline_stream_keeps_offline_reason_when_audio_required():
    stream = _stream(**VIDEO_ONLY)
    stream["stream_stats"]["resolution"] = "0x0"

    assert is_stream_dead(stream, REQUIRE) == (True, "offline")


def test_json_string_stats_are_understood():
    stream = {"stream_stats": json.dumps(_stream(**VIDEO_ONLY)["stream_stats"])}

    assert is_stream_dead(stream, REQUIRE) == (True, "low_quality")


def test_profile_threshold_config_carries_require_audio_track():
    enabled = StreamCheckerService._build_threshold_config_from_profile(None, {"require_audio_track": True})
    default = StreamCheckerService._build_threshold_config_from_profile(None, {})

    assert enabled["require_audio_track"] is True
    assert default["require_audio_track"] is False
    assert is_stream_dead(_stream(**VIDEO_ONLY), enabled) == (True, "low_quality")


def test_profile_schema_normalizes_require_audio_track():
    parsed = AutomationProfileCreateSchema.from_payload(
        {"name": "Live TV", "stream_checking": {"enabled": True, "require_audio_track": "true"}}
    )

    assert parsed.profile_data["stream_checking"]["require_audio_track"] is True


# --- require_audio_track: probe, persistence, cached re-ranking -------------


def _ffmpeg_output(audio_line):
    return f"""
Input #0, mpegts, from 'http://example.com/stream.ts':
  Duration: N/A, start: 0.000000, bitrate: N/A
    Stream #0:0: Video: h264, yuv420p, 1920x1080, 25 fps
{audio_line}
frame=  750 fps=25 q=-1.0 size=12345kB time=00:00:30.00 bitrate=3333.3kbits/s speed=1.0x
"""


@pytest.mark.parametrize("audio_line, expected", [
    ("    Stream #0:1: Audio: aac, 48000 Hz, stereo", True),
    ("    Stream #0:1: Audio: none, 48000 Hz, stereo", True),
    ("", False),
])
def test_probe_records_audio_presence_from_input_streams(audio_line, expected):
    with patch.object(stream_check_utils.subprocess, "run") as mock_run:
        mock_run.return_value = Mock(stderr=_ffmpeg_output(audio_line), returncode=0)
        result = get_stream_info_and_bitrate(url="http://example.com/stream.ts", duration=30, timeout=30)

    assert result["audio_stream_present"] is expected


def test_probe_without_stream_listing_leaves_audio_presence_unknown():
    with patch.object(stream_check_utils.subprocess, "run") as mock_run:
        mock_run.return_value = Mock(stderr="Connection refused", returncode=1)
        result = get_stream_info_and_bitrate(url="http://example.com/stream.ts", duration=30, timeout=30)

    assert result["audio_stream_present"] is None


@pytest.mark.parametrize("present", [True, False])
def test_audio_presence_round_trips_through_stats_payload(present):
    service = object.__new__(StreamCheckerService)
    analyzed = {
        "stream_id": 42,
        "resolution": "1920x1080",
        "fps": 25,
        "video_codec": "h264",
        "audio_codec": "aac" if present else "N/A",
        "audio_stream_present": present,
        "bitrate_kbps": 5300,
    }

    payload = service._prepare_stream_stats_for_batch(analyzed)
    stored = payload["stream_stats"]
    # A previous "aac" in Dispatcharr is overwritten by the merge, because the
    # explicit presence flag is part of the payload even when it is False.
    merged = {**{"audio_codec": "aac", "audio_stream_present": True}, **stored}

    assert stored["audio_stream_present"] is present
    assert is_stream_dead({"stream_stats": merged}, REQUIRE) == (
        (False, "none") if present else (True, "low_quality")
    )


# --- demote_faulty_stream_on_switch ----------------------------------------


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


@pytest.fixture
def dispatcharr(monkeypatch):
    """Fake Dispatcharr channel endpoint behind the real reorder writer."""
    state = {"uuid": "uuid-1", "streams": [10, 11, 12], "patches": [], "patch_status": 200, "apply": True}

    def fetch(url):
        assert url == "http://dispatcharr.local/api/channels/channels/1/"
        return {"id": 1, "uuid": state["uuid"], "streams": list(state["streams"])}

    def patch(url, json, headers, timeout, allow_redirects):
        assert allow_redirects is False
        assert url == "http://dispatcharr.local/api/channels/channels/1/"
        state["patches"].append(list(json["streams"]))
        if state["patch_status"] in (200, 204) and state["apply"]:
            state["streams"] = list(json["streams"])
        return _Response(state["patch_status"])

    class _Udi:
        def update_channel(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "http://dispatcharr.local")
    monkeypatch.setattr(api_utils, "fetch_data_from_url", fetch)
    monkeypatch.setattr(api_utils.http_transport, "patch", patch)
    monkeypatch.setattr(api_utils, "_get_auth_headers", lambda: {})
    monkeypatch.setattr(api_utils, "get_udi_manager", lambda: _Udi())
    monkeypatch.setattr(api_utils.time, "sleep", lambda _s: None)
    return state


def _service(tmp_path, *, demote, streams=(10, 11, 12), current_stream=10, dry_run=False):
    switch_calls = []
    udi = FakeUdi(
        statuses=[{"uuid-1": active_status(stream_id=current_stream)}],
        channels=[{"id": 1, "uuid": "uuid-1", "streams": list(streams)}],
    )
    service = make_service(
        tmp_path,
        udi=udi,
        blank_probe=lambda url, config: {"blank_detected": True},
        switch_calls=switch_calls,
    )
    service.update_config({
        "enabled": False,
        "dry_run": dry_run,
        "confirmation_count": 1,
        "demote_faulty_stream_on_switch": demote,
    })
    service._uses_default_switch_stream = True
    service._verify_active_stream_after_switch = lambda udi, target, sid, config, **kw: (True, sid, {})
    return service, switch_calls


def _run_confirmed_blank(tmp_path, **kwargs):
    service, switch_calls = _service(tmp_path, **kwargs)
    status = service.run_once(force=True)
    return switch_calls, status["recent_events"][0]


def test_demote_setting_defaults_off_and_parses_strings_strictly():
    assert normalize_config({})["demote_faulty_stream_on_switch"] is False
    assert normalize_config({"demote_faulty_stream_on_switch": True})["demote_faulty_stream_on_switch"] is True
    assert normalize_config({"demote_faulty_stream_on_switch": "true"})["demote_faulty_stream_on_switch"] is True
    for value in ("false", "0", "off", "", None, 0):
        assert normalize_config({"demote_faulty_stream_on_switch": value})["demote_faulty_stream_on_switch"] is False


def test_switch_does_not_reorder_when_setting_is_off(tmp_path, dispatcharr):
    switch_calls, event = _run_confirmed_blank(tmp_path, demote=False)

    assert switch_calls == [("uuid-1", 11, None)]
    assert event["type"] == "switch_success"
    assert dispatcharr["patches"] == []
    assert "origin_stream_demoted" not in event["details"]


def test_switch_moves_faulty_stream_to_end_when_enabled(tmp_path, dispatcharr):
    switch_calls, event = _run_confirmed_blank(tmp_path, demote=True)

    assert switch_calls == [("uuid-1", 11, None)]
    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is True
    assert dispatcharr["patches"] == [[11, 12, 10]]
    assert dispatcharr["streams"] == [11, 12, 10]


def test_faulty_stream_already_last_is_left_alone(tmp_path, dispatcharr):
    dispatcharr["streams"] = [11, 12, 10]

    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True, streams=(11, 12, 10))

    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is False
    assert dispatcharr["patches"] == []


def test_rejected_write_never_retries_with_fewer_streams(tmp_path, dispatcharr):
    dispatcharr["patch_status"] = 400

    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True)

    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is False
    assert dispatcharr["patches"] == [[11, 12, 10]]
    assert dispatcharr["streams"] == [10, 11, 12]


def test_unconfirmed_write_is_not_reported_as_demoted(tmp_path, dispatcharr):
    dispatcharr["apply"] = False

    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True)

    assert event["details"]["origin_stream_demoted"] is False


def test_channel_uuid_mismatch_refuses_reorder(tmp_path, dispatcharr):
    dispatcharr["uuid"] = "some-other-channel"

    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True)

    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is False
    assert dispatcharr["patches"] == []


def test_reorder_error_is_contained(tmp_path, monkeypatch, dispatcharr):
    def boom(_url):
        raise RuntimeError("dispatcharr unavailable")

    monkeypatch.setattr(api_utils, "fetch_data_from_url", boom)

    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True)

    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is False


def test_failed_post_switch_verification_never_reorders(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    service._uses_default_switch_stream = True
    service._verify_active_stream_after_switch = lambda *args, **kwargs: (False, 10, {})

    status = service.run_once(force=True)

    assert status["recent_events"][0]["type"] == "switch_failed"
    assert dispatcharr["patches"] == []


def test_verified_production_switch_path_reorders(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    service._uses_default_switch_stream = True
    service._verify_active_stream_after_switch = lambda *args, **kwargs: (True, 11, {})

    status = service.run_once(force=True)

    assert status["recent_events"][0]["type"] == "switch_success"
    assert dispatcharr["streams"] == [11, 12, 10]


def test_dry_run_never_reorders(tmp_path, dispatcharr):
    _switch_calls, event = _run_confirmed_blank(tmp_path, demote=True, dry_run=True)

    assert event["type"] == "dry_run_switch"
    assert dispatcharr["patches"] == []


def _snapshot(service):
    with service._lock:
        config = dict(service._config)
        config[shadow_module.CONFIG_REVISION_KEY] = service._config_revision
    return config


def _assignment():
    return {"expected_stream_ids": [10, 11, 12], "generation": shadow_module.gate.generation}


def test_current_config_snapshot_allows_reorder(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    target = {"channel_uuid": "uuid-1", "channel_id": 1, "stream_id": 10}

    assert service._demote_faulty_stream(
        1, 10, "blank", channel_uuid="uuid-1", target=target, config=_snapshot(service), **_assignment(),
    ) is True
    assert dispatcharr["streams"] == [11, 12, 10]


def test_config_saved_after_snapshot_cancels_reorder(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    stale = _snapshot(service)
    service.update_config({"channel_cooldown_seconds": 400})  # unrelated change, demotion still on
    target = {"channel_uuid": "uuid-1", "channel_id": 1, "stream_id": 10}

    assert service._demote_faulty_stream(
        1, 10, "blank", channel_uuid="uuid-1", target=target, config=stale, **_assignment(),
    ) is False
    assert dispatcharr["patches"] == []


def test_demotion_turned_off_after_snapshot_cancels_reorder(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    stale = _snapshot(service)
    stale.pop(shadow_module.CONFIG_REVISION_KEY)  # isolate the live "still enabled" check
    service.update_config({"demote_faulty_stream_on_switch": False})
    target = {"channel_uuid": "uuid-1", "channel_id": 1, "stream_id": 10}

    assert service._demote_faulty_stream(
        1, 10, "blank", channel_uuid="uuid-1", target=target, config=stale, **_assignment(),
    ) is False
    assert dispatcharr["patches"] == []


def test_demote_helper_rejects_unknown_ids(tmp_path, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    target = {"channel_uuid": "uuid-1", "channel_id": 1}
    kwargs = {"channel_uuid": "uuid-1", "target": target, "config": {}, **_assignment()}

    assert service._demote_faulty_stream(None, 10, "blank", **kwargs) is False
    assert service._demote_faulty_stream(1, None, "blank", **kwargs) is False
    assert service._demote_faulty_stream(1, 99, "blank", **kwargs) is False
    assert service._demote_faulty_stream(1, 10, "blank", **{**kwargs, "channel_uuid": None}) is False
    assert dispatcharr["patches"] == []
    assert shadow_module.DEFAULT_CONFIG["demote_faulty_stream_on_switch"] is False


def _run_with_preprobe_result(tmp_path, monkeypatch, *, reported_stream, alternative, details):
    switch_calls = []
    udi = FakeUdi(
        statuses=[{"uuid-1": active_status(stream_id=reported_stream)}],
        channels=[{"id": 1, "uuid": "uuid-1", "streams": [10, 11, 12]}],
    )
    service = make_service(
        tmp_path,
        udi=udi,
        blank_probe=lambda url, config: {"blank_detected": True},
        switch_calls=switch_calls,
    )
    monkeypatch.setattr(
        service,
        "_choose_preprobed_alternative_stream",
        lambda *args, **kwargs: (alternative, dict(details)),
    )
    service.update_config({
        "enabled": False,
        "dry_run": False,
        "confirmation_count": 1,
        "next_stream_pre_probe_enabled": True,
        "demote_faulty_stream_on_switch": True,
    })
    service._uses_default_switch_stream = True
    service._verify_active_stream_after_switch = lambda udi, target, sid, config, **kw: (True, sid, {})
    status = service.run_once(force=True)
    return switch_calls, status["recent_events"][0]


def test_unresolved_stale_origin_is_never_demoted(tmp_path, monkeypatch, dispatcharr):
    switch_calls, event = _run_with_preprobe_result(
        tmp_path, monkeypatch,
        reported_stream=10, alternative=11,
        details={"reported_current_reprobe": True},
    )

    assert switch_calls == [("uuid-1", 11, None)]
    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_source"] == "dispatcharr_proxy_status_stale_unresolved"
    assert "origin_stream_demoted" not in event["details"]
    assert dispatcharr["patches"] == []


def test_content_matched_origin_is_demoted_not_the_stale_reported_stream(tmp_path, monkeypatch, dispatcharr):
    dispatcharr["streams"] = [10, 11, 12]

    switch_calls, event = _run_with_preprobe_result(
        tmp_path, monkeypatch,
        reported_stream=11, alternative=12,
        details={"reported_current_reprobe": True, "_inferred_origin_stream_id": 10},
    )

    assert switch_calls == [("uuid-1", 12, None)]
    assert event["details"]["origin_stream_source"] == "content_matching_preprobe"
    assert event["details"]["origin_stream_demoted"] is True
    assert dispatcharr["streams"] == [11, 12, 10]


def test_slow_path_profile_lookup_honours_require_audio_track(monkeypatch):
    profile = {"stream_checking": {"enabled": True, "require_audio_track": True}}

    class _Automation:
        def get_effective_configuration(self, channel_id, group_id):
            return {"profile": profile}

    class _Udi:
        def get_channel_by_id(self, channel_id):
            return {"id": channel_id, "channel_group_id": 5}

    monkeypatch.setattr(
        "apps.automation.automation_config_manager.get_automation_config_manager",
        lambda: _Automation(),
    )
    service = object.__new__(StreamCheckerService)
    service.config = {"dead_stream_handling": {}}
    from apps.stream import stream_checker_service as checker_module

    monkeypatch.setattr(checker_module, "get_udi_manager", lambda: _Udi())

    assert service._is_stream_dead(_stream(**VIDEO_ONLY), channel_id=7) == (True, "low_quality")
    profile["stream_checking"]["require_audio_track"] = False
    assert service._is_stream_dead(_stream(**VIDEO_ONLY), channel_id=7) == (False, "none")


# --- round-2 review regressions ----------------------------------------------


def test_truncated_stderr_without_audio_line_is_unknown_not_silent():
    with patch.object(stream_check_utils.subprocess, "run") as mock_run:
        mock_run.return_value = Mock(
            stderr=_ffmpeg_output(""), returncode=0, stderr_capture_incomplete=True,
        )
        result = get_stream_info_and_bitrate(url="http://example.com/stream.ts", duration=30, timeout=30)

    assert result["audio_stream_present"] is None


def test_truncated_stderr_with_audio_line_still_counts_audio():
    with patch.object(stream_check_utils.subprocess, "run") as mock_run:
        mock_run.return_value = Mock(
            stderr=_ffmpeg_output("    Stream #0:1: Audio: aac, 48000 Hz, stereo"),
            returncode=0,
            stderr_capture_incomplete=True,
        )
        result = get_stream_info_and_bitrate(url="http://example.com/stream.ts", duration=30, timeout=30)

    assert result["audio_stream_present"] is True


def _analyzed(**extra):
    data = {"stream_id": 42, "resolution": "1920x1080", "fps": 25, "video_codec": "h264", "bitrate_kbps": 5300}
    data.update(extra)
    return data


def test_single_stream_writer_clears_presence_on_inconclusive_probe(monkeypatch):
    from apps.stream import stream_stats_writer

    sent = []
    monkeypatch.setattr(
        stream_stats_writer,
        "batch_update_stream_stats",
        lambda items, batch_size=1: (sent.extend(items), (1, 0))[1],
    )
    service = object.__new__(StreamCheckerService)

    assert service._update_stream_stats(_analyzed(audio_stream_present=None)) is True
    assert "audio_stream_present" in sent[-1]["stream_stats"]
    assert sent[-1]["stream_stats"]["audio_stream_present"] is None

    assert service._update_stream_stats(_analyzed(audio_stream_present=False)) is True
    assert sent[-1]["stream_stats"]["audio_stream_present"] is False

    assert service._update_stream_stats(_analyzed()) is True
    assert "audio_stream_present" not in sent[-1]["stream_stats"]


def test_batch_writer_distinguishes_inconclusive_from_omitted():
    service = object.__new__(StreamCheckerService)

    inconclusive = service._prepare_stream_stats_for_batch(_analyzed(audio_stream_present=None))
    omitted = service._prepare_stream_stats_for_batch(_analyzed())

    assert inconclusive["stream_stats"]["audio_stream_present"] is None
    assert "audio_stream_present" not in omitted["stream_stats"]


class _HttpResponse:
    def __init__(self, status_code):
        self.status_code = status_code


def test_reorder_makes_exactly_one_write_attempt_even_on_401(monkeypatch):
    checks = []
    patches = []

    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "http://dispatcharr.local")
    monkeypatch.setattr(
        api_utils, "fetch_data_from_url",
        lambda url: {"id": 1, "uuid": "uuid-1", "streams": [10, 11, 12]},
    )
    monkeypatch.setattr(api_utils, "_get_auth_headers", lambda: {})
    monkeypatch.setattr(api_utils, "_refresh_token", lambda: True)
    monkeypatch.setattr(
        api_utils.http_transport, "patch",
        lambda url, json, headers, timeout, allow_redirects: (patches.append(json), _HttpResponse(401))[1],
    )

    def before_write():
        checks.append(True)
        return True

    moved = api_utils.move_channel_stream_to_end(
        1, 10, expected_channel_uuid="uuid-1", expected_stream_ids=[10, 11, 12], before_write=before_write,
    )

    assert moved is False
    assert patches == [{"streams": [11, 12, 10]}]
    assert checks == [True]


def test_reorder_veto_prevents_any_write(monkeypatch):
    patches = []

    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "http://dispatcharr.local")
    monkeypatch.setattr(api_utils, "_get_auth_headers", lambda: {})
    monkeypatch.setattr(
        api_utils, "fetch_data_from_url",
        lambda url: {"id": 1, "uuid": "uuid-1", "streams": [10, 11, 12]},
    )
    monkeypatch.setattr(
        api_utils.http_transport, "patch",
        lambda *args, **kwargs: patches.append(kwargs) or _HttpResponse(200),
    )

    veto = Mock(return_value=False)
    assert api_utils.move_channel_stream_to_end(
        1, 10, expected_channel_uuid="uuid-1", expected_stream_ids=[10, 11, 12], before_write=veto,
    ) is False
    veto.assert_called_once_with()
    assert patches == []


# --- round-2 review regressions (second reviewer) -----------------------------


def test_failed_probe_never_records_missing_audio():
    with patch.object(stream_check_utils.subprocess, "run") as mock_run:
        mock_run.return_value = Mock(
            stderr=_ffmpeg_output("") + "\nConnection reset by peer\n", returncode=1,
        )
        result = get_stream_info_and_bitrate(url="http://example.com/stream.ts", duration=30, timeout=30)

    assert result["audio_stream_present"] is None


def test_analysis_exception_reports_unknown_audio_presence(monkeypatch):
    def boom(**_kwargs):
        raise RuntimeError("ffmpeg could not start")

    monkeypatch.setattr(stream_check_utils, "get_stream_info_and_bitrate", boom)
    monkeypatch.setattr(stream_check_utils.time, "sleep", lambda _s: None)

    result = stream_check_utils.analyze_stream("http://example.com/stream.ts", 42, retries=0)

    assert "audio_stream_present" in result
    assert result["audio_stream_present"] is None


def _ffprobe(streams):
    payload = json.dumps({"streams": streams, "format": {"bit_rate": "5000000"}})
    with patch.object(
        stream_check_utils, "_run_ffmpeg_with_optional_fallback",
        return_value=Mock(returncode=0, stdout=payload, stderr=""),
    ):
        return stream_check_utils._ffprobe_media_fallback(
            "http://example.com/stream.ts", timeout=10, user_agent="VLC", reason="test",
        )


VIDEO_TRACK = {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "avg_frame_rate": "30/1"}


def test_ffprobe_fallback_reports_audio_presence():
    with_audio = _ffprobe([VIDEO_TRACK, {"codec_type": "audio", "codec_name": "aac"}])
    without_audio = _ffprobe([VIDEO_TRACK])

    assert with_audio["audio_stream_present"] is True
    assert with_audio["audio_codec"] == "aac"
    assert without_audio["audio_stream_present"] is False


def test_ffprobe_fallback_prefers_audio_track_with_known_codec():
    result = _ffprobe([
        VIDEO_TRACK,
        {"codec_type": "audio", "codec_name": ""},
        {"codec_type": "audio", "codec_name": "ac3"},
    ])

    assert result["audio_stream_present"] is True
    assert result["audio_codec"] == "ac3"


def test_reorder_refuses_duplicate_stream_assignment(monkeypatch, dispatcharr):
    dispatcharr["streams"] = [10, 11, 10, 12]

    assert api_utils.move_channel_stream_to_end(
        1, 10, expected_channel_uuid="uuid-1", expected_stream_ids=[10, 11, 10, 12],
    ) is False
    assert dispatcharr["patches"] == []


def test_config_change_during_channel_read_cancels_write(tmp_path, monkeypatch, dispatcharr):
    service, _switch_calls = _service(tmp_path, demote=True)
    real_fetch = api_utils.fetch_data_from_url

    def fetch_then_disable(url):
        data = real_fetch(url)
        service.update_config({"demote_faulty_stream_on_switch": False})
        return data

    monkeypatch.setattr(api_utils, "fetch_data_from_url", fetch_then_disable)
    target = {"channel_uuid": "uuid-1", "channel_id": 1, "stream_id": 10}

    assert service._demote_faulty_stream(
        1, 10, "blank", channel_uuid="uuid-1", target=target, config=_snapshot(service), **_assignment(),
    ) is False
    assert dispatcharr["patches"] == []
