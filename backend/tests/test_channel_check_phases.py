"""Contract tests for the shared channel selection, reports and write counts."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from unittest.mock import Mock

import pytest
import requests

from apps.core import api_utils
from apps.stream.checker.bitrate import CheckerBitrateMixin
from apps.stream.checker.channel_selection import partition_streams, removes_dead_streams
from apps.stream.checker.stream_reports import checked_stream_row, probe_fields, single_stream_row
from tests.test_audio_cached_ranking import cached_channel  # noqa: F401


@pytest.mark.parametrize("value", [True, False, None, "true", 1, [], {}])
def test_removal_requires_explicit_boolean(value):
    assert removes_dead_streams({"remove_dead_streams": value}) is (value is True)


@pytest.mark.parametrize(("targets", "all_sources", "selected", "reused", "planned"), [
    (None, False, [2], [4, 1], 4),
    (None, True, [4, 2, 1], [], 4),
    ([], True, [], [4, 2, 1], 0),
    (["1", 1, 3, 4], False, [4, 1], [2], 3),
])
def test_partition_respects_targets_grace_and_protected_slots(targets, all_sources, selected, reused, planned):
    streams = [{"id": sid} for sid in (4, 3, 2, 1)]
    pending, cached, count = partition_streams(
        streams, protected_ids={3}, target_ids=targets, check_all=all_sources, checked_ids={1, 4},
    )
    assert [s["id"] for s in pending] == selected
    assert [s["id"] for s in cached] == reused
    assert count == planned
    assert streams == [{"id": sid} for sid in (4, 3, 2, 1)]


def test_visual_fallback_is_per_detector_and_never_reuses_old_audio_or_waits():
    stored = {
        "audio_health": {"old": True}, "provider_check": {"analysis_s": 100},
        "blank_probe_ran": True, "blank_detected": True,
        "freeze_probe_ran": True, "freeze_detected": True, "freeze_ratio": 0.95,
        "visual_probe_ran": True, "visual_probe_completed": True,
    }
    checked = {
        "blank_probe_ran": True, "blank_detected": False, "blank_ratio": 0.1,
        "visual_probe_ran": False, "provider_check": {"analysis_s": 3},
    }
    original = deepcopy((stored, checked))
    fields = probe_fields(checked, stored)
    assert fields["freeze_detected"] and fields["freeze_ratio"] == 0.95
    assert not fields["blank_detected"] and fields["blank_ratio"] == 0.1
    assert fields["visual_probe_ran"] is False and "visual_probe_completed" not in fields
    assert "audio_health" not in fields and fields["provider_check"] == {"analysis_s": 3}
    assert (stored, checked) == original


@pytest.mark.parametrize("reason", ["freeze", "blank", "low_quality", "offline"])
def test_shared_rows_preserve_dead_reason_and_current_evidence(reason):
    checker = CheckerBitrateMixin()
    checker._get_m3u_account_name = Mock(return_value="Provider")
    current = {
        "stream_id": 1, "stream_name": "Test", "score": 0.0, "resolution": "1920x1080",
        "dead_reason": reason, "quality_reason": reason, "audio_health": {"ok": True},
        "provider_check": {"wait_s": 2}, "loop_probe_ran": True, "loop_detected": False,
    }
    batch = checked_stream_row(checker, current, dead_ids={1}, revived_ids=[], udi=None)
    single = single_stream_row(checker, {"id": 1, "name": "Test"}, current, None, profile={}, udi=None)
    for key in ("audio_health", "provider_check", "resolution", "loop_detected", "quality_reason", "status"):
        assert batch[key] == single[key]
    assert batch["status"] == ("dead" if reason == "offline" else reason)
    checker._get_m3u_account_name.assert_called_once_with(1, None)


@pytest.mark.integration
@pytest.mark.parametrize("revive", [False, True])
@pytest.mark.parametrize("bitrate", [7000, 191])
def test_retained_stream_uses_current_measurement_with_either_revive_setting(
    cached_channel, bitrate, revive,
):
    checker, streams, scheduler, write, stats_write = cached_channel
    profile = checker._checker_get_automation_config_manager().get_profile("tv")
    profile["stream_checking"].update(
        allow_revive=revive, remove_dead_streams=False, min_bitrate=2500, m3u_priority_mode="quality",
    )
    checker.dead_streams_tracker.is_dead.side_effect = lambda url: url == streams[0]["url"]
    scheduler.check_streams_with_limits.return_value = [
        dict(stream_id=s["id"], stream_name=s["name"], stream_url=s["url"],
             resolution="1920x1080", fps=50, bitrate_kbps=bitrate if s["id"] == 1 else 6000,
             video_codec="h264", audio_codec="aac", audio_stream_present=True)
        for s in streams
    ]
    result = checker._check_channel_concurrent(
        77, forced_profile_id="tv", force_check_override=True, run_mode="teamarr_preflight",
    )
    assert not result.get("error"), result
    current = next(row for row in result["analyzed_streams"] if row["stream_id"] == 1)
    batch = next(row for row in result["checked_streams"] if row["stream_id"] == 1)
    single = single_stream_row(checker, streams[0], current, None, profile=profile, udi=None)
    inspection = next(row for row in result["preflight_inspection"]["streams"] if row["stream_id"] == 1)
    stored = next(item["stream_stats"] for item in stats_write.call_args.args[0] if item["stream_id"] == 1)
    assert inspection["action"] == "retained"
    if bitrate == 7000:
        assert write.call_args.args[1] == [1, 2]
        assert result["good_streams_count"] == 2 and result["dead_streams_count"] == 0
        checker.dead_streams_tracker.mark_as_alive.assert_called_once_with(streams[0]["url"])
        assert batch["status"] == "revived" and single["status"] == "completed"
        assert single["score"] > 0 and batch["score"] == inspection["score"] > 0
        assert stored["quality_score"] > 0 and stored["quality_reason_detail"] == "none"
    else:
        assert write.call_args.args[1] == [2, 1]
        assert result["good_streams_count"] == result["dead_streams_count"] == 1
        checker.dead_streams_tracker.mark_as_alive.assert_not_called()
        assert single["score"] == stored["quality_score"] == 0
        for row in (batch, single):
            assert row["status"] == "low_quality"
            assert row["quality_reason_detail"] == "bitrate_below_threshold"
        assert "bitrate_below_threshold" in inspection["reason"]


@pytest.mark.parametrize("changes", [
    {"measurement_incomplete": True}, {"bitrate_kbps": None, "scoring_bitrate_kbps": 7000},
    {"preempted": True}, {"failed_quality_check": True}, {"bitrate_recheck_required": True},
    {"visual_probe_ran": True, "visual_probe_completed": False},
])
def test_retained_recovery_needs_new_complete_evidence(changes):
    from apps.stream.checker.channel_selection import retained_check_passed

    fresh = {"stream_id": 1, "bitrate_kbps": 7000}
    assert retained_check_passed(fresh, assigned_ids={1}, checked_ids={1})
    assert not retained_check_passed(fresh, assigned_ids={2}, checked_ids={1})
    assert not retained_check_passed(fresh, assigned_ids={1}, checked_ids={2})
    assert not retained_check_passed({**fresh, **changes}, assigned_ids={1}, checked_ids={1})


@pytest.mark.parametrize("sample", [
    None, {"status": "cached"}, {"cached": True, "provider_limit_skipped": True},
])
def test_direct_report_marks_reused_stats_as_nonmeasurements(sample):
    checker = CheckerBitrateMixin()
    checker._calculate_stream_score = Mock(return_value=0.7)
    checker._get_stream_m3u_account_id = Mock(return_value=None)
    stream = {"id": 8, "name": "Source", "stream_stats": {"resolution": "1920x1080"}}
    row = single_stream_row(checker, stream, sample, None, profile={}, udi=None)
    assert row["from_cache"]
    assert bool(row.get("provider_limit_skipped")) == bool((sample or {}).get("provider_limit_skipped"))


@pytest.mark.parametrize("unchanged", [True, False])
def test_retained_count_uses_final_filtered_ids_and_never_requests_an_extra_read(monkeypatch, unchanged):
    current = [2] if unchanged else [3]
    fetch = Mock(side_effect=[current, [2]])
    patch = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "https://example.invalid")
    monkeypatch.setattr(api_utils, "_fetch_authoritative_channel_stream_ids", fetch)
    monkeypatch.setattr(api_utils, "patch_request", patch)
    monkeypatch.setattr(api_utils, "filter_dead_streams", lambda ids: ([sid for sid in ids if sid != 1], 1))
    counts = {}
    assert api_utils.update_channel_streams(
        7, [1, 2, 2], valid_stream_ids={1, 2}, expected_current_stream_ids=current, assignment_counts=counts,
    )
    assert counts == {"retained_streams_count": 1}
    assert fetch.call_count == (1 if unchanged else 2)
    assert patch.call_count == (0 if unchanged else 1)


def test_retry_counts_revalidated_ids_and_failed_writes_do_not_leave_a_stale_count(monkeypatch):
    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "https://example.invalid")
    udi = Mock()
    udi.get_valid_stream_ids.return_value = {2}
    monkeypatch.setattr(api_utils, "get_udi_manager", lambda: udi)
    fetch = Mock(side_effect=[[3], [3], [2], [4]])
    monkeypatch.setattr(api_utils, "_fetch_authoritative_channel_stream_ids", fetch)
    error = requests.HTTPError(response=Mock(status_code=400, text="Invalid pk"))
    patch = Mock(side_effect=[error, Mock(status_code=200)])
    monkeypatch.setattr(api_utils, "patch_request", patch)
    counts = {}
    params = dict(valid_stream_ids={1, 2}, allow_dead_streams=True,
                  expected_current_stream_ids=[3], assignment_counts=counts)
    assert api_utils.update_channel_streams(7, [1, 2], **params)
    assert counts == {"retained_streams_count": 1}
    assert not api_utils.update_channel_streams(7, [1, 2], **params)
    assert counts == {}
    assert patch.call_count == 2


@pytest.mark.integration
def test_channel_counters_distinguish_plan_from_confirmed_assignment(cached_channel):
    checker, _, _, write, _ = cached_channel
    checker._get_active_viewer_protected_stream_ids.return_value = {1}

    def confirm(channel_id, ids, *, assignment_counts, **kwargs):
        assert channel_id == 77
        assignment_counts["retained_streams_count"] = len(ids)
        return True

    write.side_effect = confirm
    result = checker._check_channel_concurrent(77, forced_profile_id="tv", force_check_override=False)
    assert not result.get("error"), result
    assert result["planned_streams_count"] == 2
    assert result["planned_skipped_count"] == 2
    assert result["peak_probe_slots"] == 0
    assert result["retained_streams_count"] == 2
    assert len(result["checked_streams"]) == 1
    assert result["checked_streams"][0]["from_cache"]
    write.assert_called_once()


@pytest.mark.integration
@pytest.mark.parametrize("workers", [1, 2])
def test_peak_tracks_overlapping_analysis_calls_and_releases_on_failure(cached_channel, monkeypatch, workers):
    checker, _, scheduler, _, _ = cached_channel
    barrier = Barrier(workers, timeout=5)

    def analyze(*, stream_id, stream_name, stream_url, **kwargs):
        if stream_name == "failed attempt":
            raise RuntimeError("interrupted")
        # A barrier gives deterministic overlap without sleeping or launching media tools.
        barrier.wait()
        return dict(stream_id=stream_id, stream_name=stream_name, stream_url=stream_url,
                    resolution="1920x1080", fps=50, bitrate_kbps=7000,
                    video_codec="h264", audio_codec="aac", audio_stream_present=True)

    def dispatch(*, streams, check_function, **kwargs):
        with pytest.raises(RuntimeError, match="interrupted"):
            check_function(stream_id=1, stream_name="failed attempt", stream_url=streams[0]["url"])
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tasks = [pool.submit(check_function, stream_id=s["id"], stream_name=s["name"],
                                 stream_url=s["url"]) for s in streams]
            return [task.result() for task in tasks]

    monkeypatch.setattr("apps.stream.stream_checker_service.analyze_stream", analyze)
    scheduler.check_streams_with_limits.side_effect = dispatch
    result = checker._check_channel_concurrent(77, forced_profile_id="tv", force_check_override=True)
    assert not result.get("error"), result
    assert result["peak_probe_slots"] == workers
    assert result["planned_streams_count"] == 2
    assert result["planned_skipped_count"] == 0
    assert len(result["checked_streams"]) == 2


@pytest.mark.integration
@pytest.mark.parametrize("reason", ["provider_capacity", "stream_in_use"])
def test_targeted_skip_excludes_non_targets_and_counts_cached_deferral_once(cached_channel, reason):
    checker, streams, scheduler, _, _ = cached_channel
    scheduler.check_streams_with_limits.return_value = [dict(
        stream_id=2, stream_name="SD", stream_url=streams[1]["url"],
        cached=True, provider_limit_skipped=True, reason_detail=reason,
        resolution="720x480", fps=25, bitrate_kbps=2000,
        video_codec="h264", audio_codec="aac", audio_stream_present=True,
    )]
    result = checker._check_channel_concurrent(
        77, forced_profile_id="tv", target_stream_ids=["2", 2], force_check_override=False,
    )
    assert not result.get("error"), result
    assert result["planned_streams_count"] == result["planned_skipped_count"] == 1
    assert result["peak_probe_slots"] == 0
    assert len(result["skipped_streams"]) == (2 if reason == "stream_in_use" else 1)
    assert 1 in [row["id"] for row in result["skipped_streams"]]


@pytest.mark.integration
def test_early_capacity_guard_counts_only_targets_and_never_guesses_assignment(cached_channel):
    checker, _, scheduler, write, _ = cached_channel
    checker._check_channel_limits.return_value = {"skipped": True, "skip_reason": "max_streams_reached"}
    result = checker._check_channel_concurrent(77, forced_profile_id="tv", target_stream_ids=[1, "1", 88])
    assert result["planned_streams_count"] == result["planned_skipped_count"] == 1
    assert result["peak_probe_slots"] == 0
    assert "retained_streams_count" not in result
    write.assert_not_called()
    scheduler.check_streams_with_limits.assert_not_called()
