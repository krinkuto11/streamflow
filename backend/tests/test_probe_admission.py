"""Scheduler budget and release contracts. Probes here are in-memory callables."""

import threading
from unittest.mock import Mock

import pytest

from apps.stream import concurrent_stream_limiter as limiter_module, probe_admission
from apps.stream.checker.bitrate import CheckerBitrateMixin
from apps.stream.checker.provider_reports import collect_provider_reports
from apps.stream.concurrent_stream_limiter import AccountStreamLimiter, SmartStreamScheduler
from tests.test_audio_cached_ranking import cached_channel  # noqa: F401


@pytest.mark.parametrize(("reason", "internal"), [
    ("timeout", True), ("checking_capacity", True), ("global_worker_limit", True),
    ("provider_capacity", False), ("active_viewers", False), ("shadow_watchers", False),
    ("provider_usage_unavailable", False), (None, False),
])
def test_parallel_loop_and_initial_probes_share_capacity_policy(reason, internal):
    normalized = SmartStreamScheduler._normalize_wait_reason(reason)
    assert SmartStreamScheduler._is_internal_capacity_wait(normalized) is internal
    assert probe_admission.is_internal_capacity_wait(normalized) is internal


class Inventory:
    def __init__(self):
        self.usage = {}

    def get_active_stream_context_per_profile(self, account_id):
        return self.usage.get(account_id, {})

    def get_m3u_account_by_id(self, account_id):
        return {"id": account_id, "max_streams": 1, "profiles": []}

    def get_stream_by_id(self, stream_id):
        return {"stream_stats": {"resolution": "1920x1080", "provider_check": {"analysis_s": 99}}}


def source(sid, aid=1):
    return {"id": sid, "url": f"https://example.invalid/{sid}", "m3u_account_id": aid}


def measured(*, stream_id, **_):
    return {"stream_id": stream_id, "status": "OK", "provider_check": {"analysis_s": 3}}


def occupancy(clients):
    return {10: {"active_streams": 1, "real_viewers": clients, "shadow_watchers": 0}}


@pytest.fixture
def scheduler():
    limiter = AccountStreamLimiter(Inventory())
    for aid in (1, 2):
        limiter.set_account_limit(aid, 1)
    return SmartStreamScheduler(limiter, global_limit=1)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds
            assert self.now < 10, "scheduler did not stop at the provider timeout"

    fake = Clock()
    monkeypatch.setattr(limiter_module, "time", fake)
    monkeypatch.setattr(probe_admission, "time", fake)
    return fake


def test_active_upstream_without_clients_has_external_timeout_and_free_sibling_runs(scheduler):
    limiter = scheduler.account_limiter
    limiter.udi_manager.usage[1] = occupancy(0)
    probe = Mock(side_effect=measured)
    terminal = Mock()
    abort = threading.Event()
    watchdog = threading.Timer(3, abort.set)
    watchdog.start()
    try:
        results = scheduler.check_streams_with_limits(
            [source(1), source(2, 2)], probe, progress_callback=terminal,
            provider_wait_timeout=0.05, abort_event=abort,
        )
    finally:
        watchdog.cancel()
    assert not abort.is_set()
    assert terminal.call_count == len(results) == 2
    assert [call.kwargs["stream_id"] for call in probe.call_args_list] == [2]
    blocked, free = sorted(results, key=lambda row: row["stream_id"])
    assert free["provider_check"]["analysis_s"] == 3
    assert free["provider_check"]["account_id"] == 2
    assert blocked["provider_limit_skipped"] and blocked["cached"]
    assert blocked["resolution"] == "1920x1080"
    assert blocked["reason_detail"] == "provider_capacity"
    report = blocked["provider_check"]
    assert "analysis_s" not in report
    assert report["wait_reasons_s"]["provider_capacity"] >= 0.05
    assert report["wait_s"] == blocked["provider_wait_s"]
    assert not any(limiter.account_checking_counts.values())


def test_repeated_preemption_has_one_budget_and_one_terminal_result(scheduler, clock):
    limiter = scheduler.account_limiter
    terminal = Mock()
    slots = threading.BoundedSemaphore(1)
    tokens = []

    def preempt(profile, account_id, reservation_token):
        tokens.append(reservation_token)
        limiter.viewer_preemption_claims[reservation_token] = (account_id, None)
        return True

    limiter.should_preempt_profile_for_viewer = preempt

    def interrupted(**kwargs):
        assert kwargs["preempt_check"]()
        clock.sleep(0.25)
        return {"stream_id": 1, "preempted": True}

    result, = scheduler.check_streams_with_limits(
        [source(1)], interrupted, progress_callback=terminal,
        provider_wait_timeout=0.75, probe_slots=slots,
    )
    assert result["skipped_reason"] == "viewer_preempted"
    report = result["provider_check"]
    # First retry can move to a free sibling immediately. Later retries
    # spend 0.5 + 0.25 seconds of a single budget, excluding probe time.
    assert report["wait_s"] == 0.75
    assert report["wait_reasons_s"] == {"viewer_preempted": 0.75}
    assert report["preemptions"] == len(set(tokens)) == 3
    assert report["preempted_s"] == 0.75
    terminal.assert_called_once_with(1, 1, result)
    assert not limiter.viewer_preemption_claims
    assert not limiter.account_reservation_authority_by_thread
    assert not any(limiter.account_checking_counts.values())
    assert slots.acquire(blocking=False)


def test_changing_external_reasons_share_budget_and_duplicate_progress_is_suppressed(scheduler, clock):
    occupancy_states = iter([occupancy(0), occupancy(0), occupancy(1)])
    scheduler.account_limiter.udi_manager.get_active_stream_context_per_profile = lambda _: next(occupancy_states)
    waits = []
    result, = scheduler.check_streams_with_limits(
        [source(1)], measured, provider_wait_timeout=1.25,
        defer_callback=lambda _, reason: waits.append(reason),
    )
    assert waits == ["provider_capacity", "active_viewers"]
    assert result["reason_detail"] == "active_viewers"
    assert result["provider_check"]["wait_reasons_s"] == {"provider_capacity": 1, "active_viewers": 0.25}
    assert clock.now == 1.25


def test_release_between_attempt_and_wait_never_loses_the_wakeup(clock):
    signal = probe_admission.SlotSignal()
    generation = signal.snapshot()
    signal.release()
    timing = probe_admission.ProbeAdmission(-0.25, 0.5)
    clock.sleep(2)
    assert timing.wait_for_retry("checking_capacity", 0, {"checking_capacity": (signal, generation)})
    assert not timing.wait_for_retry("provider_capacity", clock.now, {})
    report = timing.finish(1)
    assert report["queue_s"] == 0.25
    assert report["wait_s"] == 2.5
    assert report["wait_reasons_s"] == {"checking_capacity": 2, "provider_capacity": 0.5}


@pytest.mark.parametrize("blocked_account,reason", [(1, "checking_capacity"), (2, "global_worker_limit")])
def test_internal_release_wakes_waiter_without_external_timeout(scheduler, blocked_account, reason):
    waiting = threading.Event()
    reasons = []

    def analyze(**kwargs):
        assert waiting.wait(2)
        return measured(**kwargs)

    def on_wait(_, code):
        reasons.append(code)
        waiting.set()

    results = scheduler.check_streams_with_limits(
        [source(1), source(2, blocked_account)], analyze,
        provider_wait_timeout=0, defer_callback=on_wait,
    )
    assert reasons == [reason]
    assert len(results) == 2 and all(r["status"] == "OK" for r in results)
    assert sum(reason in r["provider_check"]["wait_reasons_s"] for r in results) == 1


def test_abort_while_deferred_does_not_publish_a_false_timeout(scheduler):
    abort, terminal = threading.Event(), Mock()
    scheduler.account_limiter.udi_manager.usage[1] = occupancy(0)
    results = scheduler.check_streams_with_limits(
        [source(1)], measured, defer_callback=lambda *_: abort.set(),
        abort_event=abort, progress_callback=terminal, provider_wait_timeout=0,
    )
    assert results == []
    terminal.assert_not_called()
    assert not any(scheduler.account_limiter.account_checking_counts.values())


def test_bitrate_retry_preserves_original_and_retry_wait_reasons():
    checker = CheckerBitrateMixin()
    checker._is_bitrate_recheck_enabled = lambda: True
    initial = dict(status="OK", stream_id=1, bitrate_recheck_required=True,
                   measurement_incomplete=True, measurement_incomplete_reason="bitrate_unavailable",
                   provider_check={"wait_s": 2, "wait_reasons_s": {"global_worker_limit": 2}})
    retry = dict(status="OK", bitrate_kbps=800, provider_check={
        "wait_s": 3, "analysis_s": 14, "queue_s": 1,
        "wait_reasons_s": {"active_viewers": 3}, "preemptions": 1, "preempted_s": 2,
    })
    checker._run_deferred_bitrate_rechecks([initial], {1: source(1)}, lambda *_: retry)
    assert initial["provider_check"] == {
        "wait_s": 2, "wait_reasons_s": {"global_worker_limit": 2}, "recheck_wait_s": 3,
        "recheck_s": 14, "recheck_queue_s": 1, "recheck_preemptions": 1,
        "recheck_preempted_s": 2, "recheck_wait_reasons_s": {"active_viewers": 3},
    }


def test_filtered_checks_and_late_viewers_keep_one_current_report():
    protected = [{"id": 3, "skip_reason": "active_viewer_protected"}]
    ranked = [{"stream_id": 1, "provider_check": {"analysis_s": 1}}]
    results = [ranked[0], {"stream_id": 2, "provider_check": {"analysis_s": 2}},
               {"stream_id": 3, "provider_limit_skipped": True, "reason_detail": "stream_in_use",
                "provider_check": {"wait_s": 0.1}}]
    skipped, filtered = collect_provider_reports(results, ranked, protected, {3: Mock(report={"mode": "basic"})})
    assert filtered == [{"analysis_s": 2}]
    assert skipped == [{"id": 3, "skip_reason": "active_viewer_protected",
                        "reason_detail": "stream_in_use", "provider_limit_skipped": True,
                        "provider_check": {"mode": "basic", "wait_s": 0.1}}]


@pytest.mark.integration
@pytest.mark.parametrize("cached", [True, False])
def test_mixed_channel_retains_skipped_assignment_without_writing_or_granting_grace(cached_channel, cached):
    service, streams, scheduler, write, stats_write = cached_channel
    scheduler.check_streams_with_limits.return_value = [
        dict(stream_id=1, stream_name="HD", stream_url=streams[0]["url"],
             resolution="1920x1080", status="SKIPPED_PROVIDER_LIMIT", cached=cached,
             provider_limit_skipped=True, reason_detail="provider_capacity",
             provider_check={"wait_s": 1, "wait_reasons_s": {"provider_capacity": 1}}),
        dict(stream_id=2, stream_name="SD", stream_url=streams[1]["url"],
             resolution="720x480", fps=25, bitrate_kbps=2000, video_codec="h264",
             audio_codec="aac", audio_stream_present=True, provider_check={"analysis_s": 1}),
    ]
    result = service._check_channel_concurrent(77, forced_profile_id="tv", force_check_override=True)
    assert not result.get("error"), result
    assert set(write.call_args.args[1]) == {1, 2}
    assert [item["stream_id"] for item in stats_write.call_args.args[0]] == [2]
    assert service.update_tracker.mark_channel_checked.call_args.kwargs["checked_stream_ids"] == [2]
    skipped, = [r for r in result["checked_streams"] + result["skipped_streams"] if r["stream_id"] == 1]
    assert skipped["provider_limit_skipped"]
    assert skipped["provider_check"]["wait_s"] == 1
    assert bool(skipped.get("from_cache")) is cached
    assert result["filtered_provider_checks"] == []
    service.dead_streams_tracker.mark_as_dead.assert_not_called()
