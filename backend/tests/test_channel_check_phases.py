"""Contract tests for the shared channel selection, reports and write counts."""

from copy import deepcopy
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
    assert result["retained_streams_count"] == 2
    assert len(result["checked_streams"]) == 1
    assert result["checked_streams"][0]["from_cache"]
    write.assert_called_once()
