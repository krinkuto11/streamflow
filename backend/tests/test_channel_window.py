"""Real scheduler and reservation ledger. No external streams or media tools."""

from collections import Counter
import threading

import pytest

from apps.stream.checker.probe_handoff import ProbeHandoff
from apps.stream.concurrent_stream_limiter import get_account_limiter
from backend.tests.test_full_check_overlap import batch, _outcomes  # noqa: F401


def _setup(batch, accounts, slots=1, workers=20):
    batch.service.config.config['concurrent_streams']['global_limit'] = workers
    for cid, providers in enumerate(accounts, 1):
        ids = []
        for n, aid in enumerate(providers, 1):
            sid = cid * 10 + n
            ids.append(sid)
            batch.accounts[aid] = dict(id=aid, name=f'Provider {aid}', is_active=True,
                                       max_streams=slots, profiles=[
                                           dict(id=100 + aid, is_active=True, is_default=True, max_streams=slots)
                                       ])
            batch.streams[sid] = dict(id=sid, name=f'Feed {sid}', m3u_account_id=aid, stream_stats={},
                                      url=f'https://test.invalid/live/u{aid}/test/{sid}')
        batch.channels[cid] = dict(id=cid, uuid=f'channel-{cid}', streams=ids, name=f'Channel {cid}')
        batch.selected[cid] = 'full'
    batch.udi.get_valid_stream_ids.return_value = set(batch.streams)
    batch.udi.get_m3u_accounts.return_value = list(batch.accounts.values())
    return tuple(range(1, len(accounts) + 1))


def _released():
    limiter = get_account_limiter()
    assert not any(limiter.account_checking_counts.values())
    assert not any(limiter.profile_checking_counts.values())
    assert not any(t.name.startswith('next-channel') for t in threading.enumerate())


@pytest.mark.parametrize('width, slots', [(3, 5), (4, 5)])
def test_shared_provider_fills_up_to_twenty_slots_and_preserves_scoring(batch, width, slots):
    ids = _setup(batch, [[1] * slots for _ in range(width)], slots=20)
    reference = batch.run(ids=ids)
    writes = list(batch.writes)
    batch.writes.clear()
    batch.commits.clear()
    batch.calls.clear()
    snapshots = []

    def snapshot():
        snapshots.append(batch.service.get_status()['queue'])

    batch.barrier = threading.Barrier(width * slots, action=snapshot)
    result = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=width)
    assert batch.commits == list(ids)
    assert _outcomes(result) == _outcomes(reference)
    assert batch.writes == writes
    assert batch.peak == len(batch.calls) == width * slots
    assert [result[i]['overlap_streams'] for i in ids] == [0] + [slots] * (width - 1)
    first, = snapshots
    assert first['in_progress'] == first['channel_overlap_limit'] == width
    assert first['queued_streams_count'] == 0
    assert first['in_progress_streams_count'] == width * slots
    assert [(r['channel_id'], r['running']) for r in first['active_channels']] == [(i, slots) for i in ids]
    _released()


def test_single_free_login_moves_through_three_channels_while_first_is_busy(batch):
    ids = _setup(batch, [[1], [2], [2], [2]], workers=2)
    last = threading.Event()

    def coordinate(sid):
        if sid == 11:
            assert last.wait(4)
        else:
            assert not batch.commits
            if sid == 41:
                last.set()

    batch.hook = coordinate
    result = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4)
    assert [s for s, *_ in batch.calls if s != 11] == [21, 31, 41]
    assert batch.peak == 2 and batch.commits == list(ids)
    assert sum(r.get('overlap_streams', 0) for r in result.values()) == 3
    _released()


@pytest.mark.parametrize('width', [3, 4])
def test_advance_does_not_wait_for_other_members_or_exceed_window(batch, width):
    ids = _setup(batch, [[i] for i in range(1, width + 2)], workers=width)
    initial = threading.Barrier(width, timeout=4)
    advance = threading.Barrier(width, timeout=4)
    snapshots = []

    def coordinate(sid):
        if sid // 10 <= width:
            initial.wait()
        if sid == (width + 1) * 10 + 1:
            assert batch.commits == [1]
            snapshots.append(batch.service.get_status()['queue'])
        if sid != 11:
            advance.wait()

    batch.hook = coordinate
    results = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=width)
    assert batch.peak == width and batch.commits == list(ids)
    assert all('checked_streams' in r for r in results.values())
    assert len(batch.calls) == width + 1
    assert [r['channel_id'] for r in snapshots[0]['active_channels'] if r['running']] == list(ids[1:])
    _released()


@pytest.mark.parametrize('stop', ['pause', 'abort', 'checkpoint'])
def test_stop_releases_all_pending_and_never_commits_speculation(batch, stop):
    ids = _setup(batch, [[1], [2], [3], [4], [5]])

    def interrupt():
        if stop == 'pause':
            batch.stop.set()
        if stop == 'abort':
            batch.service.abort_current_check.set()

    def save(cid, result):
        batch.commits.append(cid)
        if stop == 'checkpoint':
            raise RuntimeError('storage failure')

    batch.barrier = threading.Barrier(4, action=interrupt)
    kwargs = dict(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4, checkpoint_callback=save)
    if stop == 'checkpoint':
        with pytest.raises(RuntimeError, match='storage failure'):
            batch.run(**kwargs)
    else:
        batch.run(**kwargs)
    assert batch.commits == ([] if stop == 'abort' else [1])
    assert len(batch.calls) == 4
    _released()
    if stop == 'pause':
        batch.stop.clear()
        batch.barrier = None
        batch.run(ids=ids[1:], allow_channel_overlap=True, channel_overlap_limit=4)
        assert batch.commits == list(ids)
        _released()


def test_late_viewer_on_fourth_source_discards_early_result_without_dead_mark(batch, monkeypatch):
    ids = _setup(batch, [[1], [2], [3], [4, 4]])
    confirmed = threading.Event()
    finish = ProbeHandoff.finish

    def track(self, result):
        finish(self, result)
        if result['stream_id'] == 41:
            confirmed.set()

    def play(sid):
        if sid == 11:
            assert confirmed.wait(4)
            batch.udi.get_playing_stream_ids.return_value = {41}

    monkeypatch.setattr(ProbeHandoff, 'finish', track)
    batch.profile['stream_checking']['remove_dead_streams'] = True
    batch.hook = play
    results = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4)
    assert batch.commits == list(ids)
    assert [r['stream_id'] for r in results[4]['checked_streams']] == [42]
    assert [(r['id'], r['skip_reason']) for r in results[4]['skipped_streams']] == [(41, 'active_viewer_protected')]
    batch.service.dead_streams_tracker.mark_as_dead.assert_not_called()
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 41, 42])
    _released()


def test_previous_round_release_wakes_next_window(batch):
    # A ends while C holds provider 3. B should see that release and lend
    # the same login to D even though B has no other state transition.
    ids = _setup(batch, [[1], [2], [3], [3]])
    initial = threading.Barrier(3, timeout=4)
    advanced = threading.Event()
    last = threading.Event()

    def save(cid, result):
        batch.commits.append(cid)
        if cid == 1:
            advanced.set()

    def coordinate(sid):
        if sid != 41:
            initial.wait()
        if sid == 31:
            assert advanced.wait(3)
            assert not last.wait(0.1)
        if sid == 21:
            assert last.wait(4)
        if sid == 41:
            assert batch.commits == [1]
            last.set()

    batch.hook = coordinate
    results = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4, checkpoint_callback=save)
    assert batch.commits == list(ids) and batch.peak == 3
    assert results[2]['overlap_pairs'] == results[4]['overlap_streams'] == 1
    assert len(batch.calls) == 4
    _released()


def test_loop_drain_keeps_confirmed_results_from_all_later_channels(batch, monkeypatch):
    ids = _setup(batch, [[1], [2], [2], [2]])
    batch.profile['stream_checking']['loop_check_enabled'] = True
    loops = []
    monkeypatch.setattr(batch.service, '_run_loop_probes', lambda *args, **kw: loops.append(kw['channel_id']))
    confirmed = threading.Event()
    finish = ProbeHandoff.finish

    def track(self, result):
        finish(self, result)
        if result['stream_id'] == 41:
            confirmed.set()

    def wait(sid):
        if sid == 11:
            assert confirmed.wait(4)

    monkeypatch.setattr(ProbeHandoff, 'finish', track)
    batch.hook = wait
    batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=4)
    assert loops == batch.commits == list(ids)
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 41])
    _released()
