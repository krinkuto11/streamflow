"""Synthetic account inventory with real scheduler, reservations and handoffs."""

from collections import Counter
import threading
from unittest.mock import Mock

import pytest

from apps.stream.checker.spare_capacity import spare_candidates
from apps.stream.concurrent_stream_limiter import get_account_limiter
from backend.tests.test_full_check_overlap import batch, _outcomes  # noqa: F401
from backend.tests.test_shared_channel_probes import _coordinate, _shared


def _device(batch):
    _shared(batch)
    default = batch.accounts[2]['profiles'][0]
    default['max_streams'] = 2
    batch.accounts[2]['profiles'] = [default]
    for sid in (12, 22):
        batch.streams[sid]['url'] = f'rtsp://192.168.42.1:554/?programme={sid}'
    batch.udi.get_streams.return_value = list(batch.streams.values())


def _ids(batch):
    limiter = Mock(get_available_slots=Mock(return_value=2))
    limiter._resolve_profile_stream_url.side_effect = lambda row, profile: (
        True, batch.udi.apply_profile_url_transformation(row, profile=profile), ''
    )
    return [r['id'] for r in spare_candidates(
        batch.udi, limiter, [batch.streams[i] for i in (11, 12)], [batch.streams[i] for i in (21, 22)],
    )]


@pytest.mark.parametrize('case', ['independent', 'shared', 'missing', 'invalid', 'inactive', 'other_device'])
def test_local_device_capacity_isolated_from_unrelated_logins(batch, case):
    _device(batch)
    if case in ('shared', 'other_device'):
        host = '192.168.42.1' if case == 'shared' else '192.168.42.2'
        batch.udi.get_streams.return_value.append(dict(
            id=90, m3u_account_id=9, url=f'rtsps://{host}:8554/another/path?programme=90',
        ))
    elif case == 'missing':
        batch.udi.get_streams.side_effect = RuntimeError('inventory unavailable')
    elif case == 'invalid':
        batch.streams[12]['url'] = 'rtsp://unknown.invalid/programme'
    elif case == 'inactive':
        batch.accounts[2]['is_active'] = False
    assert _ids(batch) == ([21, 22] if case in ('independent', 'other_device') else [21])


def test_shared_tuner_does_not_prevent_overlapping_a_separate_provider(batch):
    _device(batch)
    batch.udi.get_streams.return_value.append(dict(
        id=90, m3u_account_id=9, url='rtsp://192.168.42.1:554/?programme=90',
    ))
    _coordinate(batch)
    results = batch.run(allow_channel_overlap=True)
    assert results[1]['overlap_pairs'] == results[2]['overlap_streams'] == 1
    assert batch.groups == [[11, 12], [22]]
    assert sorted(sid for sid, *_ in batch.calls) == [11, 12, 21, 22]


@pytest.mark.parametrize('aid', [1, 2], ids=['second-login', 'absent-on-primary'])
def test_unused_capacity_does_not_wait_for_the_last_primary_stream(batch, aid):
    _shared(batch)
    batch.channels[1]['streams'] = [11]
    batch.channels[2]['streams'] = [20 + aid]
    batch.barrier = threading.Barrier(2)
    result = batch.run(allow_channel_overlap=True)
    assert result[1]['overlap_pairs'] == result[2]['overlap_streams'] == 1
    assert batch.peak == 2 and batch.groups == [[11]]
    assert batch.commits == [1, 2]
    assert not any(get_account_limiter().account_checking_counts.values())


def _chain(batch):
    _shared(batch)
    batch.channels[4] = dict(id=4, uuid='channel-4', name='Channel 4', streams=[41, 42])
    batch.selected[4] = 'full'
    for sid in (31, 32, 41, 42):
        aid = sid % 10
        batch.streams[sid] = dict(batch.streams[10 + aid], id=sid, name=f'Feed {sid}',
                                  url=f'https://test.invalid/live/u{aid}/test/{sid}')
    batch.udi.get_valid_stream_ids.return_value = set(batch.streams)


@pytest.mark.parametrize('keep_running', [True, False])
def test_rolling_window_four_channels_limit_and_checkpoint_order(batch, keep_running):
    _chain(batch)
    # One login per provider makes the expected handoff deterministic.
    # With a second login another eligible source can legitimately start too.
    for account in batch.accounts.values():
        account['profiles'] = account['profiles'][:1]
        account['max_streams'] = 1
    ids = (1, 2, 3, 4)
    reference = batch.run(ids=ids)
    writes = list(batch.writes)
    batch.writes.clear()
    batch.commits.clear()
    batch.calls.clear()
    batch.groups.clear()
    barriers = [threading.Barrier(2, timeout=2) for _ in range(4)]

    def probe(sid):
        # C needs a committed A, D needs committed A and B.
        assert len(batch.commits) >= sid // 10 - 2
        if sid in (11, 12):
            barriers[0].wait()
        if sid in (12, 21):
            barriers[1].wait()
        if keep_running:
            if sid in (21, 32):
                barriers[2].wait()
            if sid in (31, 42):
                barriers[3].wait()
        else:
            if sid in (22, 31):
                barriers[2].wait()
            if sid in (32, 41):
                barriers[3].wait()

    batch.hook = probe
    results = batch.run(ids=ids, allow_channel_overlap=True)
    assert batch.commits == list(ids)
    assert _outcomes(results) == _outcomes(reference)
    assert batch.writes == writes
    assert batch.peak == 2
    assert all(r['overlap_pairs'] == 1 for r in list(results.values())[:3])
    assert [results[c]['overlap_streams'] for c in ids] == [0, 1, 1, 1]
    assert Counter(s for s, *_ in batch.calls) == Counter([11, 12, 21, 22, 31, 32, 41, 42])
    assert not any(get_account_limiter().account_checking_counts.values())
    assert not any(t.name.startswith('next-channel') for t in threading.enumerate())


def test_last_stream_carried_into_single_source_channel_can_overlap_the_next(batch):
    _chain(batch)
    batch.channels[2]['streams'] = [21]
    batch.channels[3]['streams'] = [32]
    first = threading.Barrier(2, timeout=3)
    second = threading.Barrier(2, timeout=3)

    def probe(sid):
        if sid in (12, 21):
            first.wait()
        if sid in (21, 32):
            second.wait()

    batch.hook = probe
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert batch.commits == [1, 2, 3] and batch.peak == 2
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 32]
    assert results[1]['overlap_pairs'] == results[2]['overlap_pairs'] == results[3]['overlap_streams'] == 1


def test_new_priority_work_interrupts_a_rolling_window_before_the_third_channel(batch, monkeypatch):
    _chain(batch)
    _coordinate(batch)
    drained = []
    waiting = batch.service.check_queue.queued_metadata

    def drain():
        if waiting:
            drained.append(list(batch.commits))
            waiting.clear()

    def checkpoint(cid, result):
        batch.commits.append(cid)
        if cid == 1:
            waiting[90] = {'source': 'teamarr_preflight'}

    monkeypatch.setattr(batch.service, '_drain_specialized_queue_entries', drain)
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True, checkpoint_callback=checkpoint)
    assert drained == [[1, 2]]
    assert results[1]['overlap_pairs'] == 1 and 'overlap_admissions' not in results[2]
    assert batch.commits == [1, 2, 3]


def test_viewer_uses_the_second_slot_while_primary_measures(batch):
    _shared(batch)
    batch.channels[1]['streams'] = [11]
    batch.channels[2]['streams'] = [21]
    batch.udi.get_active_streams_for_account.side_effect = lambda aid: int(aid == 1)
    batch.udi.get_active_streams_count_per_profile.side_effect = lambda aid: {21: 1} if aid == 1 else {}
    batch.udi.get_active_streams_for_profile.side_effect = lambda pid: int(pid == 21)
    results = batch.run(allow_channel_overlap=True)
    assert batch.peak == 1 and results[1].get('overlap_pairs', 0) == 0
    assert [s for s, *_ in batch.calls] == [11, 21]
    assert batch.commits == [1, 2]
