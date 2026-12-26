"""Pair visibility using real scheduler transitions and synthetic analyzers only."""

import json
import threading
from unittest.mock import Mock

import pytest
from flask import Flask

from apps.api.stream_checker_handlers import get_stream_checker_status_response
from apps.stream.checker.bitrate_progress import create_bitrate_progress
from apps.stream.checker.overlap_progress import OverlapProgress, active_overlap
from backend.tests.test_full_check_overlap import batch  # noqa: F401


def _tracker(generation=7):
    return OverlapProgress(
        generation,
        (1, 'News & Sports', [
            dict(id=11, m3u_account_id=9, name='private', url='https://private', username='private',
                 provider_check={'account_id': 55}),
            dict(id=12, m3u_account=10, password='private'),
        ]),
        (2, 'https://private', [dict(id=21, m3u_account_id=11), dict(id=22, m3u_account_id=9)]),
        {9: 'Shared', 10: 'Shared', 11: 'login=private'},
    )


def _state(tracker):
    return dict(generation=tracker.generation, active=True, current_channel=1, overlap_progress=tracker)


def _assert_counts(row, *, pending=0, running=0, waiting=0, finished=0, skipped=0):
    assert row['total'] == pending + running + waiting + finished + skipped
    assert [row[name] for name in ('pending', 'running', 'waiting', 'finished', 'skipped')] == [
        pending, running, waiting, finished, skipped,
    ]
    assert sum(account['running'] for account in row['accounts']) == running


def test_stream_transitions_are_disjoint_keep_duplicate_account_names_and_drop_private_fields():
    tracker = _tracker()
    before = tracker.snapshot()
    tracker.start(11)
    tracker.start(11)
    tracker.start(12)
    tracker.start(21)
    tracker.defer(22, 'global_worker_limit')
    first, second = tracker.snapshot()
    assert [row['phase'] for row in before] == ['queued', 'queued']
    assert first['channel_name'] == 'News & Sports'
    assert first['accounts'] == [
        {'account_id': 9, 'name': 'Shared', 'running': 1},
        {'account_id': 10, 'name': 'Shared', 'running': 1},
    ]
    _assert_counts(first, running=2)
    _assert_counts(second, running=1, waiting=1)
    assert second['wait_reasons'] == ['global_limit']
    assert 'private' not in json.dumps([first, second])
    assert not tracker.overlapped  # Two reservations alone are not analyzer evidence.
    tracker.defer(21, 'viewer_preempted')
    tracker.defer(22, 'checking_capacity')
    waiting = tracker.snapshot()[1]
    _assert_counts(waiting, waiting=2)
    assert waiting['wait_reasons'] == ['provider_capacity', 'viewers']
    tracker.start(21)
    tracker.finish(21, {'status': 'Error', 'error': 'private'})
    tracker.finish(22, {'provider_limit_skipped': True})
    tracker.start(22)  # a late callback cannot resurrect a terminal row
    second = tracker.snapshot()[1]
    _assert_counts(second, finished=1, skipped=1)
    assert second['phase'] == 'awaiting_validation' and not second['wait_reasons']
    assert 'private' not in json.dumps(second)


def test_refused_or_interrupted_speculation_is_pending_not_skipped_or_measured():
    tracker = _tracker()
    tracker.start(21)
    tracker.finish(11)
    tracker.finish(12)
    assert tracker.snapshot()[0]['phase'] == 'waiting_for_pair'
    tracker.release(21)
    tracker.finish(21, {'status': 'Error'})
    tracker.defer(22, 'unknown private reason')
    assert not tracker.snapshot()[1]['wait_reasons']
    tracker.close_round()
    saved = tracker.snapshot()
    _assert_counts(saved[0], finished=2)
    _assert_counts(saved[1], pending=2)
    assert saved[1]['phase'] == 'queued'
    tracker.start(22)
    tracker.finish(21)
    assert tracker.snapshot() == saved


def test_primary_can_save_while_second_is_measuring_and_still_admitting_work():
    tracker = _tracker()
    tracker.start(11)
    tracker.finish(12)
    tracker.start(21)
    tracker.defer(22, 'viewer_preempted')
    with tracker.probing(21):
        with tracker.probing(11):
            assert tracker.overlapped
        tracker.finish(11)
        tracker.primary_complete()
        first, second = tracker.snapshot()
        assert first['phase'] == 'saving' and second['phase'] == 'measuring'
        _assert_counts(first, finished=2)
        _assert_counts(second, running=1, waiting=1)
        assert second['wait_reasons'] == ['viewers']
        tracker.start(22)
        _assert_counts(tracker.snapshot()[1], running=2)
    tracker.finish(21)
    tracker.primary_complete()
    tracker.release(21)  # Cannot withdraw a confirmed probe.
    tracker.start(11)  # A late primary admission cannot resurrect the first pass.
    first, second = tracker.snapshot()
    assert first['phase'] == 'saving' and not second['wait_reasons']
    _assert_counts(first, finished=2)
    _assert_counts(second, running=1, finished=1)
    tracker.finish(22)
    tracker.close_round()
    assert tracker.snapshot()[1]['phase'] == 'awaiting_validation'
    _assert_counts(tracker.snapshot()[1], finished=2)


def test_primary_followup_survives_round_close_and_interrupted_second_is_not_measured():
    tracker = _tracker()
    for sid in (11, 12, 21):
        tracker.finish(sid)
    tracker.start(22)
    tracker.primary_complete()
    tracker.begin_followup('rechecking', [11])
    tracker.defer(11, 'checking_capacity', followup=True)
    tracker.release(22)
    tracker.finish(22)  # Stale completion after withdrawal.
    tracker.close_round()
    tracker.primary_complete()
    first, second = tracker.snapshot()
    assert first['phase'] == 'rechecking' and first['wait_reasons'] == ['provider_capacity']
    _assert_counts(first, waiting=1, finished=1)
    _assert_counts(second, pending=1, finished=1)
    tracker.finish(11, followup=True)
    assert tracker.snapshot()[0]['phase'] == 'saving'
    assert not tracker.overlapped


def test_only_concurrent_first_probes_count_even_on_exception_or_late_replay():
    tracker = _tracker()
    with pytest.raises(RuntimeError), tracker.probing(11), tracker.probing(12):
        raise RuntimeError('probe error')
    with tracker.probing(21):
        assert not tracker.overlapped
    with tracker.probing(11), tracker.probing(21):
        assert tracker.overlapped
    tracker.close_round()
    assert tracker.overlapped
    clean = _tracker()
    clean.close_round()
    with clean.probing(11), clean.probing(21):
        assert not clean.overlapped


def test_pair_is_detached_after_clear_and_cannot_publish_into_next_batch():
    tracker = _tracker()
    state = _state(tracker)
    assert active_overlap(state, 1) is tracker
    assert active_overlap(state, 2) is None
    for changed in ({'generation': 8}, {'active': False}, {'current_channel': 2}, {'overlap_progress': None}):
        assert active_overlap({**state, **changed}) is None
    fresh = _tracker(8)
    tracker.start(21)
    _assert_counts(active_overlap(_state(fresh)).snapshot()[1], pending=2)


def test_full_check_exposes_both_channels_only_while_real_initial_workers_are_active(batch):
    observations, trackers = [], []

    def observe():
        observations.append(batch.service.get_status()['queue'])
        trackers.append(active_overlap(batch.service.sync_batch_state))

    # All four synthetic analyzers must be inside their calls. No sleep or polling.
    batch.barrier = threading.Barrier(4, action=observe, timeout=3)
    batch.run(allow_channel_overlap=True)
    snapshot, = observations
    pair, = trackers
    assert pair.overlapped
    assert snapshot['active_channel_count'] == 2
    first, second = snapshot['active_channels']
    assert [first['channel_id'], second['channel_id']] == [1, 2]
    for row in (first, second):
        assert row['phase'] == 'measuring'
        _assert_counts(row, running=2)
        assert row['accounts'][0]['account_id'] == row['channel_id']
        assert row['accounts'][0]['name'] == batch.accounts[row['channel_id']]['name']
    assert batch.commits == [1, 2] and len(batch.calls) == 4
    assert not any(row['active_channels'] for row in batch.status)
    assert not batch.service.get_status()['queue']['active_channels']


def test_spare_round_reports_the_whole_second_channel_and_measures_pending_source_once(batch):
    # Account 1 can serve B once it finishes A. Account 2 is still busy with A.
    # The independent third account is outside the optional wave.
    for account in batch.accounts.values():
        account['profiles'][0]['max_streams'] = 2
    for sid, account in ((12, 2), (21, 1), (22, 3)):
        batch.streams[sid].update(m3u_account_id=account, url=f'https://test.invalid/live/u{account}/test/{sid}')
    snapshots = []

    def observe():
        snapshots.append(batch.service.get_status()['queue']['active_channels'])

    measuring = threading.Barrier(2, action=observe, timeout=3)
    batch.hook = lambda sid: measuring.wait() if sid in (12, 21) else None
    batch.run(allow_channel_overlap=True)
    (first, second), = snapshots
    _assert_counts(first, running=1, finished=1)
    _assert_counts(second, running=1, pending=1)
    assert first['accounts'][0]['account_id'] == 2 and second['accounts'][0]['account_id'] == 1
    assert sorted(sid for sid, *_ in batch.calls) == [11, 12, 21, 22]
    assert batch.commits == [1, 2]
    assert not batch.service.get_status()['queue']['active_channels']


def test_status_endpoint_exposes_only_active_pair_and_never_steals_queue_entries(batch):
    service = batch.service
    service.update_tracker.get_last_global_check.return_value = None
    captured = []

    def observe(cid, **kwargs):
        state = service.sync_batch_state
        tracker = _tracker(state['generation'])
        state['overlap_progress'] = tracker
        tracker.defer(11, 'checking_capacity')
        tracker.defer(21, 'active_viewers')
        with Flask(__name__).app_context():
            response = get_stream_checker_status_response(
                get_stream_checker_service=lambda: service,
                concurrent_streams_enabled_key='concurrent_streams.enabled',
                concurrent_streams_global_limit_key='concurrent_streams.global_limit',
            )
            captured.append(response.get_json()['queue'])
        return {'planned_streams_count': 2, 'planned_skipped_count': 0}

    service._check_channel_concurrent = observe
    assert service.get_status()['queue']['active_channels'] == []
    assert 'error' not in batch.run(ids=[1])[1]
    queue, = captured
    assert queue['entries_complete'] is False and queue['in_progress_entries'] == []
    assert queue['wait_reasons'] == ['provider_capacity', 'viewers']
    assert [row['channel_id'] for row in queue['active_channels']] == [1, 2]
    assert 'private' not in json.dumps(queue['active_channels'])
    assert not batch.status[0]['active_channels']
    assert not service.get_status()['queue']['active_channels']
    assert 'overlap_progress' not in service.sync_batch_state


def _completed_round():
    tracker = _tracker()
    for sid in (11, 12, 21):
        tracker.finish(sid, {'status': 'OK'})
    tracker.release(22)
    tracker.close_round()
    return tracker


def test_bitrate_followup_counts_only_a_reserved_probe_and_preserves_partial_second():
    tracker = _completed_round()
    service = Mock(sync_batch_state=_state(tracker))
    service._is_stream_dead.return_value = (True, 'dead')
    callbacks = create_bitrate_progress(
        service, _threshold_config={}, analysis_params={}, apply_reserved_profile_progress=lambda row, _: row,
        bitrate_recheck_progress_context={}, capture_stream_statuses=lambda: (1, []),
        channel_id=1, channel_name='News', completed_count=[2], priority_m3u_ids=[], priority_mode='quality',
        profile_progress_context={}, publish_stream_status_progress=Mock(), scoring_weights={},
        smart_scheduler=Mock(), stream_statuses={11: {}}, stream_statuses_lock=threading.RLock(), total_streams=2,
    )
    initial = {'stream_id': 11}
    callbacks.bitrate_recheck_started(initial, 1, 1)
    _assert_counts(tracker.snapshot()[0], finished=1, pending=1)
    callbacks.bitrate_recheck_defer_callback({'id': 11}, 'active_viewers')
    _assert_counts(tracker.snapshot()[0], finished=1, waiting=1)
    callbacks.bitrate_recheck_start_callback({'id': 11})
    first, second = tracker.snapshot()
    assert first['phase'] == 'rechecking'
    _assert_counts(first, finished=1, running=1)
    _assert_counts(second, finished=1, pending=1)
    callbacks.bitrate_recheck_completed(initial, 'unavailable', 1, 1)
    _assert_counts(tracker.snapshot()[0], finished=2)
    assert tracker.snapshot()[0]['phase'] == 'saving'


def test_loop_followup_does_not_count_an_unreserved_candidate(batch, monkeypatch):
    tracker = _completed_round()
    batch.service.sync_batch_state = _state(tracker)
    before, during = [], []
    limiter = Mock()
    limiter.acquire.return_value = True, 'acquired'
    limiter.should_preempt_profile_for_viewer.return_value = False

    def reserve(stream):
        before.append(tracker.snapshot()[0])
        return True, 'acquired', {'id': 1}, stream['url']

    def probe(**kwargs):
        during.append(tracker.snapshot()[0])
        return False, None, 90

    limiter.reserve_profile_for_stream_with_url.side_effect = reserve
    monkeypatch.setattr('apps.stream.concurrent_stream_limiter.get_account_limiter', lambda: limiter)
    monkeypatch.setattr('apps.stream.concurrent_stream_limiter.initialize_account_limits', lambda accounts: True)
    monkeypatch.setattr('apps.stream.stream_check_utils._probe_stream_for_loops', probe)
    batch.service._run_loop_probes([{'stream_id': 11, 'score': 0.9, 'status': 'OK'}], channel_id=1)
    _assert_counts(before[0], pending=1, finished=1)
    assert during[0]['phase'] == 'loop_testing'
    _assert_counts(during[0], running=1, finished=1)
    _assert_counts(tracker.snapshot()[0], finished=2)
    assert not tracker.overlapped
