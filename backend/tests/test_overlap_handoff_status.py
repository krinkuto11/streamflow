"""Read-only handoff snapshots must follow live callbacks without claiming work."""

import json
import threading

import pytest

from apps.stream.checker.overlap_progress import active_overlap, status_channels
from apps.stream.checker.probe_handoff import ProbeHandoff
from backend.tests.test_channel_window import _setup, _released
from backend.tests.test_full_check_overlap import batch  # noqa: F401


def _queue(batch):
    return batch.service.get_status()['queue']


def _rows(queue):
    return [(row['channel_id'], row['running'], row['finished']) for row in queue['active_channels']]


def _idle(batch):
    queue = _queue(batch)
    assert queue['active_channels'] == []
    assert queue['channel_overlap_primary_id'] is None
    assert 'overlap_status_handoff' not in batch.service.sync_batch_state
    _released()


def test_checkpoint_and_head_preparation_follow_remaining_workers_in_order(batch, monkeypatch):
    ids = _setup(batch, [[1], [2], [3], [4]], workers=4)
    batch.channels[3]['name'] = 'https://private.invalid/channel'
    together = threading.Barrier(4, timeout=4)
    finish_third = threading.Event()
    third_finished = threading.Event()
    start_next = threading.Event()
    finish = ProbeHandoff.finish
    check = batch.service._check_channel_concurrent
    observed = []

    def notify(self, result):
        finish(self, result)
        if result['stream_id'] == 31:
            third_finished.set()

    def coordinate(sid):
        together.wait()
        if sid == 31:
            assert finish_third.wait(4)
        elif sid != 11:
            assert start_next.wait(4)

    def save(cid, result):
        batch.commits.append(cid)
        if cid == 1:
            state = batch.service.sync_batch_state
            assert active_overlap(state) is None
            before = _queue(batch)
            assert before['channel_overlap_primary_id'] == 2
            assert _rows(before) == [(2, 1, 0), (3, 1, 0), (4, 1, 0)]
            assert before['eta_active_stream_workers'] == 3
            assert 'private' not in json.dumps(before['active_channels'])
            assert status_channels(dict(state, generation=999)) == []
            assert status_channels(dict(state, current_channel=4)) == []
            assert status_channels(dict(state, active=False)) == []
            finish_third.set()
            assert third_finished.wait(4)
            assert _rows(_queue(batch)) == [(2, 1, 0), (3, 0, 1), (4, 1, 0)]
            assert _rows(before) == [(2, 1, 0), (3, 1, 0), (4, 1, 0)]

    def prepare(cid, **kwargs):
        if cid == 2:
            observed.append(_queue(batch))
            start_next.set()
        return check(cid, **kwargs)

    monkeypatch.setattr(ProbeHandoff, 'finish', notify)
    monkeypatch.setattr(batch.service, '_check_channel_concurrent', prepare)
    batch.hook = coordinate
    batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4, checkpoint_callback=save)
    assert _rows(observed[0]) == [(2, 1, 0), (3, 0, 1), (4, 1, 0)]
    assert batch.commits == list(ids)
    assert sorted(sid for sid, *_ in batch.calls) == [11, 21, 31, 41]
    _idle(batch)


@pytest.mark.parametrize('providers,worker,expected', [
    ([[1], [2], [1], [1]], 21, [(2, 1, 0)]),
    ([[1], [1], [2]], 31, [(2, 0, 0), (3, 1, 0)]),
])
def test_actual_prefix_only_including_an_empty_middle_member(batch, providers, worker, expected):
    ids = _setup(batch, providers, workers=2)
    together = threading.Barrier(2, timeout=4)
    release = threading.Event()
    seen = []

    def coordinate(sid):
        if sid in (11, worker):
            together.wait()
        if sid == worker:
            assert release.wait(4)

    def save(cid, result):
        if cid == 1:
            seen.append(_queue(batch))
            release.set()

    batch.hook = coordinate
    batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4, checkpoint_callback=save)
    first, = seen
    assert first['channel_overlap_primary_id'] == 2
    assert _rows(first) == expected
    assert first['in_progress'] == len(expected)
    assert first['queued'] + len(expected) + 1 == len(ids)
    assert len(batch.calls) == len(ids)
    _idle(batch)


def test_declined_next_window_yields_to_regular_detail_and_requeues_its_followers(batch, monkeypatch):
    ids = _setup(batch, [[1], [2], [3]], workers=3)
    batch.barrier = threading.Barrier(3)
    snapshots = []
    recheck = batch.service._run_deferred_bitrate_rechecks

    def observe(results, *args, **kwargs):
        if results and results[0]['stream_id'] == 21:
            snapshots.append(_queue(batch))
        return recheck(results, *args, **kwargs)

    def save(cid, result):
        if cid == 1:
            batch.barrier = None
            batch.udi.is_channel_active.side_effect = lambda channel: channel == 3

    monkeypatch.setattr(batch.service, '_run_deferred_bitrate_rechecks', observe)
    batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=3, checkpoint_callback=save)
    second, = snapshots
    assert second['channel_overlap_primary_id'] == 2
    assert second['active_channels'] == []
    assert second['in_progress'] == second['in_progress_streams_count'] == 1
    assert second['queued'] == second['queued_streams_count'] == 1
    _idle(batch)


def test_abort_hides_live_handoff_before_worker_drain(batch):
    ids = _setup(batch, [[1], [2]], workers=2)
    together = threading.Barrier(2, timeout=4)
    release = threading.Event()

    def coordinate(sid):
        together.wait()
        if sid == 21:
            assert release.wait(4)

    def stop(cid, result):
        assert cid == 1 and _rows(_queue(batch)) == [(2, 1, 0)]
        batch.service.abort_current_check.set()
        queue = _queue(batch)
        assert not queue['active_channels'] and queue['channel_overlap_primary_id'] is None
        release.set()

    batch.hook = coordinate
    result = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4, checkpoint_callback=stop)
    assert list(result) == [1]
    _idle(batch)


@pytest.mark.parametrize('enabled', [True, False])
def test_last_single_channel_exposes_only_its_numeric_primary_when_enabled(batch, enabled):
    snapshots = []
    batch.hook = lambda sid: snapshots.append(_queue(batch))
    batch.run(ids=(3,), allow_channel_overlap=enabled, channel_overlap_limit=4)
    assert snapshots and all(not row['active_channels'] for row in snapshots)
    assert all(row['channel_overlap_primary_id'] == (3 if enabled else None) for row in snapshots)
    _idle(batch)
