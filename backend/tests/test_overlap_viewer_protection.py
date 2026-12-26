"""Replay must not publish stale probes after a viewer takes over the same source."""

import threading
from unittest.mock import Mock

import pytest

from apps.stream.checker.probe_handoff import ProbeHandoff
from backend.tests.test_full_check_overlap import batch  # noqa: F401
from backend.tests.test_shared_channel_probes import _coordinate, _shared


def _prepare(batch, monkeypatch, *, when, change, retry=False):
    """Finish B21 during A, then change playback before takeover or during B22."""
    _shared(batch)
    _coordinate(batch)
    batch.profile['stream_checking']['remove_dead_streams'] = True
    batch.service.config.config['stream_analysis']['bitrate_recheck_enabled'] = True
    analyze = batch.service._checker_analyze_stream

    def initial(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id == 21:
            if retry:
                result.update(status='OK', bitrate_kbps=None, measurement_incomplete=True,
                              measurement_incomplete_reason='missing_bitrate', bitrate_recheck_required=True)
            else:
                result.update(status='Error', elapsed_time=1.5, resolution='0x0', fps=0, bitrate_kbps=0)
        return result

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', initial)
    confirmed = threading.Event()
    finish = ProbeHandoff.finish

    def notify(self, result):
        finish(self, result)
        if result['stream_id'] == 21:
            confirmed.set()

    monkeypatch.setattr(ProbeHandoff, 'finish', notify)
    coordinate = batch.hook

    def coordinate_playback(sid):
        coordinate(sid)
        if sid == 12:
            assert confirmed.wait(3)
            if when == 'before':
                change()
        if sid == 22 and when == 'during':
            change()

    batch.hook = coordinate_playback


def _assert_protected(batch, second, reason):
    assert [row['stream_id'] for row in second['checked_streams']] == [22]
    assert [(row['id'], row['skip_reason']) for row in second['skipped_streams']] == [(21, reason)]
    assert second['dead_streams_count'] == second['overlap_streams'] == 0
    assert second['planned_skipped_count'] == 1
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 22]
    assert batch.writes == [(1, [12, 11]), (2, [21, 22])]
    assert batch.stats == [2, 1]
    assert batch.status[-1]['analyzed_streams_count'] == 3
    batch.service.dead_streams_tracker.mark_as_dead.assert_not_called()


@pytest.mark.parametrize('when,retry', [('before', False), ('during', False), ('during', True)])
def test_viewer_on_another_channel_takes_over_carried_probe(batch, monkeypatch, when, retry):
    def play():
        # No viewer on B itself. A different channel uses B21.
        batch.udi.get_playing_stream_ids.return_value = {21}

    _prepare(batch, monkeypatch, when=when, change=play, retry=retry)
    results = batch.run(allow_channel_overlap=True)
    _assert_protected(batch, results[2], 'active_viewer_protected')


def test_rolling_transfer_discard_is_local_to_the_watched_source(batch, monkeypatch):
    # While the second channel owns the queue, a viewer starts playing
    # its earlier measurement and a third channel borrows a different slot.
    def play():
        batch.udi.get_playing_stream_ids.return_value = {21}

    together = threading.Barrier(2, timeout=3, action=play)
    _prepare(batch, monkeypatch, when='during', change=together.wait)
    coordinate = batch.hook

    def overlap(sid):
        coordinate(sid)
        if sid == 31:
            together.wait()

    batch.hook = overlap
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert results[2]['overlap_pairs'] == results[3]['overlap_streams'] == 1
    assert results[2]['overlap_streams'] == 0
    assert [row['stream_id'] for row in results[2]['checked_streams']] == [22]
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 22, 31, 32]
    assert batch.stats == [2, 1, 2]
    assert batch.writes == [(1, [12, 11]), (2, [21, 22]), (3, [32, 31])]
    assert batch.status[-1]['analyzed_streams_count'] == 5
    batch.service.dead_streams_tracker.mark_as_dead.assert_not_called()


@pytest.mark.parametrize('when,invalid', [('before', None), ('during', [True]), ('during', RuntimeError())])
def test_unavailable_playback_never_grants_grace_or_changes_visibility(batch, monkeypatch, when, invalid):
    def unavailable():
        if isinstance(invalid, Exception):
            batch.udi.get_playing_stream_ids.side_effect = invalid
        else:
            batch.udi.get_playing_stream_ids.return_value = invalid

    _prepare(batch, monkeypatch, when=when, change=unavailable)
    results = batch.run(allow_channel_overlap=True)
    _assert_protected(batch, results[2], 'provider_usage_unavailable')
    assert results[2]['good_streams_count'] == 1
    assert batch.service._apply_channel_visibility_after_check.call_count == 1
    assert batch.service.update_tracker.mark_channel_checked.call_args.kwargs['checked_stream_ids'] == [22]


@pytest.mark.parametrize('late_status,reason', [
    ({'third': {'active': True, 'stream': {'id': '21'}}}, 'active_viewer_protected'),
    ({'third': {'active': True}}, 'provider_usage_unavailable'),
    ({'third': {'active': False, 'client_count': '1'}}, 'provider_usage_unavailable'),
    (RuntimeError('proxy unavailable'), 'provider_usage_unavailable'),
])
def test_authoritative_status_precedes_stale_public_fallback(batch, monkeypatch, late_status, reason):
    # The normal public getter still returns an empty set on proxy errors.
    strict = Mock(return_value={})
    monkeypatch.setattr(type(batch.udi), '_get_authoritative_proxy_status', strict, raising=False)
    batch.udi._is_channel_status_active.side_effect = lambda row: row['active']

    def transition():
        if isinstance(late_status, Exception):
            strict.side_effect = late_status
        else:
            strict.return_value = late_status

    _prepare(batch, monkeypatch, when='during', change=transition)
    results = batch.run(allow_channel_overlap=True)
    _assert_protected(batch, results[2], reason)
    assert strict.call_count == 2


def test_disjoint_pair_filters_playback_once_for_all_carried_ids(batch, monkeypatch):
    strict = Mock(return_value={'third': {'active': True, 'stream_id': 21}})
    monkeypatch.setattr(type(batch.udi), '_get_authoritative_proxy_status', strict, raising=False)
    batch.udi._is_channel_status_active.side_effect = lambda row: row['active']
    second = batch.run(allow_channel_overlap=True)[2]
    assert [row['stream_id'] for row in second['checked_streams']] == [22]
    assert second['planned_skipped_count'] == second['overlap_streams'] == 1
    assert strict.call_count == 2


def test_sequential_run_never_adds_playback_queries(batch, monkeypatch):
    strict = Mock(return_value={})
    monkeypatch.setattr(type(batch.udi), '_get_authoritative_proxy_status', strict, raising=False)
    results = batch.run(allow_channel_overlap=False)
    assert all(len(row['checked_streams']) == 2 for row in results.values())
    strict.assert_not_called()
    batch.udi.get_playing_stream_ids.assert_not_called()
