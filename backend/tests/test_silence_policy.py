"""Silence evidence, ranking and write-back in normal Quality Checks."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.stream.silence_policy import SILENT_AUDIO_STATS_FIELDS, SilencePolicy
from tests.test_audio_cached_ranking import cached_channel


SOURCE = {"id": 1, "url": "http://provider.invalid/1"}
CONFIG = {"silent_audio_check_enabled": True, "silent_audio_action": "remove"}


def measurement(detected=True, **extra):
    return {
        "audio_stream_present": True, "silent_audio_probe_ran": True,
        "silent_audio_track_count": 2, "silent_audio_detected": detected,
        "silent_audio_ratio": 1.0 if detected else 0.0,
        "silent_audio_duration_secs": 30 if detected else 0,
        "silent_audio_probe_reason": "none" if detected is not None else "incomplete",
        **extra,
    }


@pytest.mark.parametrize("change", [
    {"silent_audio_confirmations": 3}, {"silent_audio_action": "demote"},
    {"silent_audio_noise_db": -40}, {"silent_audio_min_duration_seconds": 5},
    {"silent_audio_ratio_threshold": 0.8}, {"minimum_probe_completion_percent": 90},
    {"profile_id": "different"}, {"url": "https://provider.invalid/new"}, {"id": 2},
])
def test_prior_evidence_must_match_source_profile_and_policy(change):
    first = measurement()
    assert SilencePolicy("tv", CONFIG).evaluate(first, SOURCE, {}) is None
    assert "provider" not in first["silent_audio_confirmation_fingerprint"]
    policy = SilencePolicy(change.get("profile_id", "tv"), {**CONFIG, **change})
    for cached in (True, False):
        sample = measurement()
        assert policy.evaluate(sample, {**SOURCE, **change}, first, cached=cached) is None
        assert sample.get("silent_audio_confirmation_count", 0) == (0 if cached else 1)


@pytest.mark.parametrize("invalid", [
    {"silent_audio_detected": None}, {"silent_audio_probe_ran": False},
    {"silent_audio_track_count": 0}, {"silent_audio_track_count": True},
    {"silent_audio_ratio": float("nan")}, {"silent_audio_ratio": 0.8},
    {"silent_audio_ratio": 1.01}, {"silent_audio_duration_secs": 9.9},
    {"silent_audio_probe_reason": "incomplete"}, {"audio_stream_present": None},
    {"audio_stream_present": False}, {"ffmpeg_exit_code": 1},
    {"elapsed_time": 2, "ffmpeg_duration": 30}, {"status": "Error"},
    {"measurement_incomplete": True}, {"preempted": True},
    {"silent_audio_detected": False, "silent_audio_ratio": 1.0, "silent_audio_duration_secs": 30},
])
def test_inconclusive_probe_breaks_streak_without_confirming_recovery(invalid):
    policy = SilencePolicy("tv", CONFIG)
    previous = measurement()
    policy.evaluate(previous, SOURCE, {})
    sample = measurement(**invalid)
    assert policy.evaluate(sample, SOURCE, previous) is None
    assert sample["silent_audio_detected"] is None
    assert sample["silent_audio_confirmation_count"] == 0
    assert policy.evaluate(measurement(), SOURCE, sample) is None


@pytest.mark.parametrize("count", [-1, True, 3, 1.5, "1", None])
def test_corrupt_persisted_counts_cannot_trigger_removal(count):
    policy = SilencePolicy("tv", CONFIG)
    previous = measurement()
    policy.evaluate(previous, SOURCE, {})
    previous["silent_audio_confirmation_count"] = count
    assert policy.evaluate(measurement(), SOURCE, previous) is None


def probe(stream, detected, **extra):
    hd = stream["id"] == 1
    return {
        "stream_id": stream["id"], "stream_name": stream["name"], "stream_url": stream["url"],
        "resolution": "1920x1080" if hd else "720x480", "fps": 50 if hd else 25,
        "bitrate_kbps": 7000 if hd else 2000, "video_codec": "h264", "audio_codec": "aac",
        "status": "OK", **measurement(detected), **extra,
    }


@pytest.fixture
def channel(cached_channel):
    service, streams, scheduler, write, stats_write = cached_channel
    checking = service._checker_get_automation_config_manager().get_profile("tv")["stream_checking"]
    checking.update(**CONFIG, require_audio_track=False)
    service.progress = Mock()

    def run(detected=True, *, targets=(1, 2), profile="tv", sequential=False,
            first=None, second=None, scheduler_callback=None):
        write.reset_mock()
        stats_write.reset_mock()
        scheduler.reset_mock()
        sources = {s["id"]: s for s in streams}
        results = {
            1: probe(streams[0], detected, **(first or {})),
            2: probe(streams[1], False, **(second or {})),
        }
        scheduler.check_streams_with_limits.side_effect = scheduler_callback
        scheduler.check_streams_with_limits.return_value = [results[sid] for sid in targets]
        check = service._check_channel_sequential if sequential else service._check_channel_concurrent
        response = check(77, forced_profile_id=profile, force_check_override=False,
                         target_stream_ids=list(targets))
        assert not response.get("error"), response
        write.assert_called_once()
        payload = {}
        if stats_write.called:
            for item in stats_write.call_args.args[0]:
                sid = item["stream_id"]
                payload[sid] = item["stream_stats"]
                sources[sid]["stream_stats"].update(payload[sid])
        return SimpleNamespace(
            order=write.call_args.args[1], options=write.call_args.kwargs,
            rows={s["stream_id"]: s for s in response["checked_streams"]},
            response=response, sent=payload,
        )

    return SimpleNamespace(run=run, settings=checking, streams=streams, scheduler=scheduler,
                           service=service, tracker=service.dead_streams_tracker)


@pytest.mark.integration
@pytest.mark.parametrize("sequential", [True, False])
def test_report_only_does_not_change_ranking_or_tracker_even_when_confirmed(channel, sequential):
    channel.settings.update(silent_audio_action="report_only", remove_dead_streams=True)
    reference = channel.run(profile="optional", sequential=sequential)
    assert "silence_config" not in channel.scheduler.check_streams_with_limits.call_args.kwargs
    for count in (1, 2, 2):
        result = channel.run(sequential=sequential)
        row = result.rows[1]
        assert result.order == reference.order == [1, 2]
        assert row["score"] == reference.rows[1]["score"] > 0
        assert row["silent_audio_confirmation_count"] == count
        assert row["silent_audio_confirmed"] is (count == 2)
        assert "silent_audio_confirmation_fingerprint" not in row
        assert "quality_reason_detail" not in row
        assert result.response["good_streams_count"] == 2
    channel.tracker.mark_as_dead.assert_not_called()
    channel.tracker.mark_as_alive.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("sequential", [True, False])
def test_audio_health_reports_fresh_warnings_without_changing_score_or_tracker(channel, sequential):
    channel.settings.update(silent_audio_check_enabled=False)
    reference = channel.run(sequential=sequential)
    channel.settings.update(audio_health_enabled=True)
    report = {"reason": "none", "tracks": 1, "warnings": ["left_silent"]}
    fresh = channel.run(first={"audio_health": report}, sequential=sequential)
    config = channel.scheduler.check_streams_with_limits.call_args.kwargs["silence_config"]
    assert config["audio_health_enabled"] and config["audio_health_stereo_enabled"]
    assert not config.get("silent_audio_check_enabled")
    assert fresh.order == reference.order and fresh.rows[1]["score"] == reference.rows[1]["score"] > 0
    assert fresh.rows[1]["audio_health"] == report
    assert "audio_health" not in fresh.sent[1]
    cached = channel.run(first={"audio_health": report, "cached": True, "provider_limit_skipped": True})
    assert "audio_health" not in cached.rows[1]
    channel.tracker.mark_as_dead.assert_not_called()
    channel.tracker.mark_as_alive.assert_not_called()


@pytest.mark.integration
def test_audio_health_does_not_change_silence_confirmation_or_live_progress(channel):
    report = {"reason": "none", "tracks": 2, "warnings": ["quiet"]}

    def scheduler(**kwargs):
        assert kwargs["silence_config"]["audio_health_enabled"]
        assert kwargs["silence_config"]["silent_audio_check_enabled"]
        sample = probe(channel.streams[0], True, audio_health=report)
        kwargs["progress_callback"](1, 1, sample)
        return [sample]

    channel.settings.update(silent_audio_action="report_only")
    assert channel.run(targets=(1,)).rows[1]["silent_audio_confirmation_count"] == 1
    channel.settings.update(audio_health_enabled=True)
    result = channel.run(targets=(1,), scheduler_callback=scheduler)
    assert result.rows[1]["silent_audio_confirmation_count"] == 2
    assert result.rows[1]["audio_health"] == report
    assert any(s.get("audio_health") == report for call in channel.service.progress.update.call_args_list
               for s in call.kwargs.get("streams_detail") or [])


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["absolute", "same_resolution", "playlist_score",
                                 "score_playlist", "equal", "quality"])
def test_demote_keeps_stream_and_uses_same_policy_for_cached_and_mixed_batches(channel, mode):
    channel.settings.update(silent_audio_action="demote", remove_dead_streams=True, m3u_priority_mode=mode)
    first = channel.run()
    assert first.order == [1, 2]
    assert first.sent[1]["silent_audio_confirmation_count"] == 1
    assert channel.run(targets=()).rows[1]["silent_audio_confirmation_count"] == 1
    assert channel.run(targets=(2,)).order == [1, 2]
    for targets in ((1,), (), (2,)):
        result = channel.run(targets=targets)
        assert result.order == [2, 1]
        assert result.rows[1]["quality_reason_detail"] == "silent_audio"
        assert result.rows[1]["score"] == 0
        assert result.rows[1]["silent_audio_confirmation_count"] == 2
        assert result.response["dead_streams_count"] == 0
        assert result.response["good_streams_count"] == 1
        if 1 not in targets:
            assert not (set(result.sent.get(1, {})) & set(SILENT_AUDIO_STATS_FIELDS))
    assert channel.run(targets=(), profile="optional").order == [1, 2]
    assert channel.run(False).order == [1, 2]
    assert channel.run().rows[1]["silent_audio_confirmation_count"] == 1
    channel.tracker.mark_as_dead.assert_not_called()
    channel.tracker.mark_as_alive.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("action", ["demote", "remove"])
@pytest.mark.parametrize("limit", [0, 1])
def test_silence_policy_respects_channel_and_provider_limits(channel, action, limit):
    channel.settings.update(stream_limit=1, provider_stream_limit=limit,
                            silent_audio_confirmations=1, silent_audio_action=action)
    result = channel.run()
    assert result.order == [2]
    assert result.rows[1]["quality_reason_detail"] == "silent_audio"
    if action == "remove":
        channel.tracker.mark_as_dead.assert_called_once()
    else:
        channel.tracker.mark_as_dead.assert_not_called()


@pytest.mark.integration
def test_offline_stream_cannot_take_last_slot_from_demoted_fallback(channel):
    channel.settings.update(stream_limit=1, silent_audio_confirmations=1,
                            silent_audio_action="demote", remove_dead_streams=True)
    result = channel.run(second={"resolution": "0x0", "bitrate_kbps": 0})
    assert result.order == [1]
    assert result.rows[1]["score"] == 0
    assert result.rows[2]["quality_reason"] == "offline"


@pytest.mark.integration
def test_explicit_remove_does_not_enable_removal_of_unrelated_failures(channel):
    channel.settings.update(remove_dead_streams=False, silent_audio_confirmations=1)
    result = channel.run(second={"resolution": "0x0", "bitrate_kbps": 0})
    assert result.order == [2]
    assert result.options["allow_dead_streams"] is True
    assert result.rows[1]["quality_reason_detail"] == "silent_audio"
    assert result.rows[2]["quality_reason"] == "offline"
    assert channel.service.update_tracker.mark_channel_checked.call_args.kwargs["checked_stream_ids"] == [2]
    assert {call.kwargs["reason"] for call in channel.tracker.mark_as_dead.call_args_list} == {
        "silent_audio", "offline",
    }


@pytest.mark.integration
def test_revive_requires_a_conclusive_non_silent_probe_and_profile_permission(channel):
    channel.settings.update(silent_audio_confirmations=1)
    assert channel.run().order == [2]
    channel.tracker.is_dead.side_effect = lambda url: url == SOURCE["url"]
    channel.tracker.get_dead_reason.return_value = "silent_audio"
    assert channel.run(None).order == [2]
    channel.tracker.mark_as_alive.assert_not_called()
    channel.settings["allow_revive"] = False
    assert channel.run(False).order == [2]
    channel.tracker.mark_as_alive.assert_not_called()
    channel.settings["allow_revive"] = True
    result = channel.run(False)
    channel.tracker.mark_as_alive.assert_called_once_with(SOURCE["url"])
    assert result.rows[1]["status"] == "revived"
    assert result.order == [1, 2]


@pytest.mark.integration
@pytest.mark.parametrize("require_audio_track", [False, True])
def test_missing_track_cannot_reinstate_a_previously_removed_source(channel, require_audio_track):
    channel.settings.update(silent_audio_confirmations=1, require_audio_track=require_audio_track)
    assert channel.run().order == [2]
    channel.tracker.is_dead.side_effect = lambda url: url == SOURCE["url"]
    channel.tracker.get_dead_reason.return_value = "silent_audio"
    result = channel.run(None, first={"audio_stream_present": False, "silent_audio_track_count": 0,
                                      "silent_audio_probe_reason": "no_audio_track"})
    assert result.order == [2]
    assert result.rows[1]["silent_audio_confirmation_count"] == 0
    channel.tracker.mark_as_alive.assert_not_called()
    channel.tracker.update_dead_reason.assert_not_called()


@pytest.mark.integration
def test_missing_track_is_a_separate_failure(channel):
    channel.settings.update(silent_audio_confirmations=1, require_audio_track=True)
    result = channel.run(None, first={"audio_stream_present": False, "silent_audio_track_count": 0,
                                      "silent_audio_probe_reason": "no_audio_track"})
    assert result.order == [2, 1]
    assert result.rows[1]["quality_reason_detail"] == "no_audio_track"
    assert result.rows[1]["silent_audio_confirmation_count"] == 0


@pytest.mark.integration
def test_capacity_skip_and_cached_removal_do_not_mutate_tracker_or_count(channel):
    assert channel.run().order == [1, 2]
    assert channel.run().order == [2]
    channel.tracker.reset_mock()
    for targets, first in [((), {}), ((1,), {"cached": True, "provider_limit_skipped": True})]:
        result = channel.run(targets=targets, first=first)
        assert result.order == [2, 1]
        assert result.rows[1]["silent_audio_confirmed"] is True
        assert result.rows[1]["score"] == 0
        assert result.sent == {}
    channel.tracker.mark_as_dead.assert_not_called()
    channel.tracker.mark_as_alive.assert_not_called()


@pytest.mark.integration
def test_provider_cache_cannot_replay_another_profiles_silence_report(channel):
    channel.settings.update(silent_audio_confirmations=1, silent_audio_action="demote")
    confirmed = channel.run()
    skipped = {**confirmed.sent[1], "cached": True, "provider_limit_skipped": True}
    for profile in ("optional", "tv"):
        channel.settings["silent_audio_noise_db"] = -35
        result = channel.run(targets=(1,), profile=profile, first=skipped)
        assert result.order == [1, 2]
        assert not (set(result.rows[1]) & set(SILENT_AUDIO_STATS_FIELDS))
        assert "quality_reason_detail" not in result.rows[1]


@pytest.mark.integration
def test_live_progress_and_deferred_bitrate_retry_cannot_confirm_twice(channel):
    def scheduler(**kwargs):
        if "progress_callback" not in kwargs:
            assert "silence_config" not in kwargs
            return [probe(channel.streams[0], True)]
        assert kwargs["silence_config"]["silent_audio_action"] == "remove"
        initial = probe(channel.streams[0], True, bitrate_kbps=None, bitrate_recheck_required=True)
        kwargs["progress_callback"](1, 1, initial)
        assert "silent_audio_confirmation_count" not in initial
        return [initial]

    for count in (1, 2):
        channel.service.progress.reset_mock()
        result = channel.run(targets=(1,), scheduler_callback=scheduler)
        assert channel.scheduler.check_streams_with_limits.call_count == 2
        assert result.rows[1]["silent_audio_confirmation_count"] == count
        assert result.order == ([1, 2] if count == 1 else [2])
        progress = [s for call in channel.service.progress.update.call_args_list
                    for s in (call.kwargs.get("streams_detail") or [])
                    if s.get("id") == 1 and "silent_audio_confirmation_count" in s]
        assert progress
        assert {s["silent_audio_confirmation_count"] for s in progress} == {count}
        assert (progress[-1]["score"] == 0) is (count == 2)
    channel.tracker.mark_as_dead.assert_called_once()
