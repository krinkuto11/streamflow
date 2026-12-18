"""Audio preferences rank input metadata without probing a stream again."""
from copy import deepcopy
import shutil
import subprocess
from unittest.mock import patch

import pytest

from apps.api.schemas import AutomationProfileCreateSchema, AutomationProfileUpdateSchema
from apps.automation.automation_config_manager import AutomationConfigManager
from apps.core.exceptions import ValidationError
from apps.stream import stream_check_utils as probe, stream_checker_service
from apps.stream.audio_codec_scoring import AUDIO_CODEC_GROUPS, audio_codec_points, normalize_scoring_weights
from apps.stream.preflight_inspection import public_inspection
from tests.test_audio_cached_ranking import cached_channel
from tests.test_audio_probe_presence import AUDIO, OUTPUT, PROGRESS, URL, VIDEO, _read_ffmpeg
from tests.test_preflight_stream_reuse import evidence, seed
from tests.test_sport_and_startup_scoring import checker, SPORTS


@pytest.mark.parametrize("schema", [AutomationProfileCreateSchema, AutomationProfileUpdateSchema])
@pytest.mark.parametrize("bad", [
    [], None, {"aac": 1.01}, {"aac": -1}, {"aac": "0.5"}, {"aac": False}, {"ac3": None},
    {"aac": float("nan")}, {"aac": float("inf")}, {"unsupported": .5},
])
def test_bad_bonuses_are_rejected_even_without_stream_settings(schema, bad):
    with pytest.raises(ValidationError, match="audio_codecs"):
        schema.from_payload({"name": "Profile", "scoring_weights": {"audio_codecs": bad}})


def test_audio_weights_round_trip_and_reset_without_changing_other_weights():
    manager = object.__new__(AutomationConfigManager)
    weights = {**SPORTS, "audio_codecs": {"aac": 0, "eac3": .05, "ac3": .02}}
    created = AutomationProfileCreateSchema.from_payload({"name": "Profile", "scoring_weights": weights})
    profile_id = manager.create_profile(created.profile_data)
    assert manager.get_profile(profile_id)["scoring_weights"] == {
        **SPORTS, "audio_codecs": {"eac3": .05, "ac3": .02},
    }
    reset = AutomationProfileUpdateSchema.from_payload({"scoring_weights": {**SPORTS, "audio_codecs": {}}})
    assert manager.update_profile(profile_id, reset.profile_data)
    assert manager.get_profile(profile_id)["scoring_weights"] == SPORTS
    assert "aac" in weights["audio_codecs"]


def test_malformed_stored_bonuses_do_not_break_old_profiles():
    bad = {"unknown": 1, "aac": .05, "mp3": True, "ac3": float("inf")}
    assert normalize_scoring_weights({**SPORTS, "audio_codecs": bad}) == {
        **SPORTS, "audio_codecs": {"aac": .05},
    }
    assert normalize_scoring_weights({**SPORTS, "audio_codecs": "bad"}) == SPORTS


@pytest.mark.parametrize("codec,group", [
    *((name, name) for name in sorted(AUDIO_CODEC_GROUPS)),
    (" E-AC-3 ", "eac3"), ("EAC3", "eac3"), ("AC-3", "ac3"), ("aac-latm", "aac_latm"),
    ("pcm_s16le", "pcm"), ("pcm_bluray", "pcm"), ("wmav2", "wma"),
    ("libopus", "opus"), ("dca", "dts"), ("dolby_e", "other"), ("N/A", "other"),
])
def test_codec_group_matches_once(codec, group):
    facts = dict(audio_stream_present=True, audio_codec=codec)
    assert audio_codec_points(facts, {group: .07}) == .07
    if group != "other":
        assert audio_codec_points(facts, {"other": 1}) == 0


def test_bonus_is_opt_in_and_respects_classification_and_adjustments(checker):
    row = dict(resolution="1920x1080", fps=50, bitrate_kbps=7000, video_codec="h264",
               audio_codec="eac3", audio_stream_present=True)
    base = checker._calculate_stream_score(row, scoring_weights=SPORTS)
    assert "audio" not in row["score_breakdown"]["contributions"]
    weights = {**SPORTS, "audio_codecs": {"eac3": .05, "other": 1}}
    assert checker._calculate_stream_score(row, scoring_weights=weights) == pytest.approx(base + .05)
    assert row["score_breakdown"]["contributions"]["audio"] == .05
    assert checker._calculate_stream_score(dict(row, audio_codec="aac"), scoring_weights=weights) == base
    assert checker._calculate_stream_score(dict(row, audio_stream_present=False), scoring_weights=weights) == base
    assert audio_codec_points({}, weights["audio_codecs"]) == 0
    row.update(startup_time_ms=6000)
    weights.update(use_startup_time=True, startup_target_ms=3000)
    assert checker._calculate_stream_score(row, scoring_weights=weights) == .84
    row["failed_quality_check"] = True
    assert checker._calculate_stream_score(row, scoring_weights=weights) == 0
    assert "score_breakdown" not in row


@pytest.mark.integration
@pytest.mark.parametrize("sequential", [True, False])
def test_new_profile_rescores_cached_tracks_without_overwriting_stats(cached_channel, sequential):
    service, streams, scheduler, write, stats_write = cached_channel
    profile = stream_checker_service.get_automation_config_manager().get_profile("optional")
    streams[0]["stream_stats"] = dict(streams[1]["stream_stats"], audio_codec="eac3")
    original = deepcopy(streams)
    run = service._check_channel_sequential if sequential else service._check_channel_concurrent
    for codec, order in [("aac", [2, 1]), ("eac3", [1, 2])]:
        profile["scoring_weights"] = {"audio_codecs": {codec: .05}}
        result = run(77, forced_profile_id="optional", force_check_override=False)
        assert not result.get("error"), result
        assert write.call_args.args[1] == order
        rows = {item["stream_id"]: item for item in result["checked_streams"]}
        assert rows[order[0]]["audio_codec"] == codec
        assert rows[order[0]]["score_breakdown"]["contributions"]["audio"] == .05
        assert rows[order[1]]["score_breakdown"]["contributions"]["audio"] == 0
    scheduler.check_streams_with_limits.assert_not_called()
    stats_write.assert_not_called()
    assert streams == original


def test_preflight_reuses_measurement_after_bonus_change_but_detects_changed_codec(evidence):
    seed(evidence)
    evidence["profile"]["scoring_weights"] = {"audio_codecs": {"aac": .05}}
    assert evidence["prepare"]().target_ids == []
    evidence["streams"][0]["stream_stats"]["audio_codec"] = "mp3"
    assert evidence["prepare"]().target_ids == [1]


def test_preflight_exposes_only_safe_contributions():
    raw = {"audio_codec": "ac3", "score_breakdown": {"contributions": {
        "audio": .05, "codec": .1, "custom": .7, "bitrate": float("inf"),
    }}}
    row = public_inspection({"streams": [raw]})["streams"][0]
    assert row["audio_codec"] == "ac3"
    assert row["score_breakdown"]["contributions"] == {"audio": .05, "codec": .1}


def test_new_track_with_missing_metadata_clears_previous_codec(checker):
    row = dict(stream_id=1, audio_stream_present=True, audio_codec="N/A", audio_channels=2)
    stats = checker._prepare_stream_stats_for_batch(row)["stream_stats"]
    assert stats["audio_codec"] is None
    assert stats["audio_channels"] == 2
    assert stats["audio_bitrate"] is None


def test_input_headers_keep_first_identified_track_or_first_default_including_unknown():
    second = "  Stream #0:2: Audio: ac3, 44100 Hz, stereo\n"
    unknown = "  Stream #0:3: Audio: unknown\n"
    default = "  Stream #0:4: Audio: eac3 (default)\n"

    def read(tracks):
        return _read_ffmpeg(VIDEO + tracks + OUTPUT + AUDIO + PROGRESS)

    assert read(AUDIO + second)["audio_codec"] == "aac"
    assert read(unknown + second)["audio_codec"] == "ac3"
    assert read(AUDIO + "  Stream #0:3: Audio: unknown (default)\n")["audio_codec"] == "N/A"
    selected = read(AUDIO + default + second + "  Stream #0:5: Audio: mp3 (default)\n")
    assert selected["audio_codec"] == "eac3"
    for field in ("audio_channels", "audio_bitrate", "audio_sample_rate", "channel_layout"):
        assert selected[field] is None


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Requires FFmpeg")
def test_real_multitrack_clip_has_same_default_track_in_both_readers(tmp_path):
    clip = tmp_path / "multitrack.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=12",
        "-f", "lavfi", "-i", "sine=r=48000", "-t", "3",
        "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "1:a",
        "-c:v", "mpeg2video", "-c:a:0", "aac", "-c:a:1", "ac3", "-ac:a:1", "2", "-c:a:2", "mp2",
        "-disposition:a:0", "0", "-disposition:a:1", "default", "-disposition:a:2", "0", str(clip),
    ], capture_output=True, timeout=15, check=True)

    def use_fixture(command, **kwargs):
        args = list(command)
        args[args.index(URL)] = str(clip)
        idx = args.index("-user_agent")
        del args[idx:idx + 2]  # Local files have no HTTP options.
        if "-re" in args:
            args.remove("-re")
        return subprocess.run(args, stdout=subprocess.PIPE if args[0] == "ffprobe" else subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True, timeout=15, check=True)

    with patch.object(probe, "_run_ffmpeg_with_optional_fallback", side_effect=use_fixture) as run:
        result = probe.get_stream_info_and_bitrate(URL, duration=2)
        run.assert_called_once()
        fallback = probe._ffprobe_media_fallback(URL, timeout=10, user_agent="VLC", reason="fixture")
    for row in (result, fallback):
        assert row["audio_stream_present"] is True
        assert row["audio_codec"] == "ac3"
        assert row["audio_channels"] == 2
        assert row["audio_sample_rate"] == 48000
