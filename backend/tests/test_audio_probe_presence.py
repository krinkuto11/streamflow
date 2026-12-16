"""Regression coverage for ambiguous audio measurements and stats merging."""

import json
import subprocess
from unittest.mock import patch

import pytest

from apps.core.api_utils import _merge_stream_stats_update
from apps.core.stream_stats_utils import is_stream_dead
from apps.stream import stream_check_utils as probe, stream_stats_writer
from apps.stream.stream_checker_service import StreamCheckerService


URL = "http://media.invalid/channel.ts"
VIDEO = "Input #0, mpegts, from 'channel.ts':\n  Stream #0:0[0x100]: Video: h264, 160x90, 25 fps\n"
AUDIO = "  Stream #0:1[0x101](eng): Audio: aac (LC), 48000 Hz, mono, 72 kb/s\n"
OUTPUT = "Output #0, mpegts, to 'pipe:1':\n"
PROGRESS = "frame= 750 time=00:00:30.00 bitrate=3333.3kbits/s\n"


def _read_ffmpeg(stderr, *, incomplete=False):
    completed = subprocess.CompletedProcess([], 0, stderr=stderr)
    completed.stderr_capture_incomplete = incomplete
    with patch.object(probe, "_run_ffmpeg_with_optional_fallback", return_value=completed):
        return probe.get_stream_info_and_bitrate(URL, duration=30)


@pytest.mark.parametrize(("stderr", "expected"), [
    (VIDEO + OUTPUT + AUDIO + PROGRESS, False),  # Output tracks do not prove input audio.
    (VIDEO + "  Stream #0:1[0x101]: Unknown: none\n" + OUTPUT + PROGRESS, None),
    (VIDEO, None),  # Capture ended before the input stream list did.
    ("[h264 @ 0x1234] error while decoding MB 6 2\n" + VIDEO + OUTPUT + PROGRESS, None),
    ("[mpegts @ 0x1234] Packet corrupt (stream = 0, dts = 129600).\n"
     + VIDEO + AUDIO + OUTPUT + PROGRESS, True),
    ("Input #0, mpegts, from 'radio.ts':\n" + AUDIO + OUTPUT + PROGRESS, True),
])
def test_audio_evidence_in_ffmpeg_headers(stderr, expected):
    result = _read_ffmpeg(stderr)
    assert result["audio_stream_present"] is expected
    assert result["status"] == "OK"


def test_bounded_capture_cannot_silently_discard_an_audio_header():
    capture = probe._BoundedProbeStderr(visual=False)
    capture.feed(VIDEO)
    capture.feed(AUDIO.rstrip() + " " * capture._MAX_LINE)
    capture.feed("\n" + OUTPUT + PROGRESS)
    capture.finish()
    result = _read_ffmpeg(capture.render(), incomplete=capture.incomplete)
    assert result["audio_stream_present"] is None


@pytest.mark.parametrize(("extra", "stderr", "expected"), [
    ([], "[h264 @ 0x1234] error while decoding MB 6 2", None),
    ([{"codec_type": "audio"}], "decoder error", True),
    ([{"codec_type": "unknown"}], "", None),
    ([{}], "", None),
    ([{"codec_type": "subtitle"}, {"codec_type": "data"}], "", False),
])
def test_ffprobe_exit_zero_can_still_have_inconclusive_audio(extra, stderr, expected):
    video = {"codec_type": "video", "width": 160, "height": 90, "codec_name": "h264"}
    completed = subprocess.CompletedProcess(
        [], 0, stdout=json.dumps({"streams": [video, *extra]}), stderr=stderr,
    )
    with patch.object(probe, "_run_ffmpeg_with_optional_fallback", return_value=completed):
        result = probe._ffprobe_media_fallback(URL, timeout=10, user_agent="VLC", reason="ffmpeg_timeout")
    assert result["audio_stream_present"] is expected
    assert result["status"] == "OK"


def test_ffprobe_malformed_stream_list_is_not_usable():
    completed = subprocess.CompletedProcess([], 0, stdout='{"streams": [null]}', stderr="")
    with patch.object(probe, "_run_ffmpeg_with_optional_fallback", return_value=completed):
        assert probe._ffprobe_media_fallback(URL, timeout=10, user_agent="VLC", reason="test") is None


@pytest.mark.parametrize(("retry", "audio"), [(False, ""), (True, ""), (True, AUDIO)])
def test_short_probe_or_failed_retry_cannot_leave_a_stale_audio_verdict(retry, audio):
    partial = _read_ffmpeg(VIDEO + audio + OUTPUT + PROGRESS)
    partial["elapsed_time"] = 0.1
    with patch.object(probe, "get_stream_info_and_bitrate", side_effect=[partial, OSError("retry failed")]):
        result = probe.analyze_stream(URL, 42, retries=int(retry), retry_delay=0, ffmpeg_duration=30)
    assert result["attempt"] == 1 + int(retry)
    assert result["status"] == ("Error" if retry else "OK")
    assert result["audio_stream_present"] is None


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("video_codec", ["h264", "N/A", None])
def test_confirmed_absence_replaces_stale_audio_metadata(batch, video_codec):
    service = object.__new__(StreamCheckerService)
    incoming = dict(stream_id=42, video_codec=video_codec, audio_stream_present=False,
                    audio_codec="N/A", resolution="160x90", bitrate_kbps=1200)
    old = dict(audio_codec="aac", audio_sample_rate=48000, audio_channels=2,
               audio_bitrate=128, channel_layout="stereo")
    if batch:
        payload = service._prepare_stream_stats_for_batch(incoming)
    else:
        with patch.object(stream_stats_writer, "batch_update_stream_stats", return_value=(1, 0)) as write:
            assert service._update_stream_stats(incoming)
        payload = write.call_args.args[0][0]
    stats = _merge_stream_stats_update(
        {**old, "video_codec": "h264", "codec": "h264"}, payload["stream_stats"]
    )
    assert all(stats.get(key) is None for key in old)
    assert stats["audio_stream_present"] is False
    verdict = is_stream_dead({"stream_stats": stats}, {"require_audio_track": True})
    assert (verdict.reason_detail == "no_audio_track") is (video_codec == "h264")


@pytest.mark.parametrize("cached", [{"status": "cached"}, {"cached": True}])
@pytest.mark.parametrize("present", [False, None])
def test_cached_scores_do_not_overwrite_newer_track_measurements(cached, present):
    service = object.__new__(StreamCheckerService)
    stats = service._prepare_stream_stats_for_batch({
        **cached, "stream_id": 42, "score": 17, "video_codec": "h264",
        "audio_stream_present": present, "audio_codec": "N/A",
    })["stream_stats"]
    assert stats["quality_score"] == 17
    assert not {"audio_stream_present", "video_codec", "audio_codec", "audio_channels",
                "audio_sample_rate", "audio_bitrate", "channel_layout"}.intersection(stats)
