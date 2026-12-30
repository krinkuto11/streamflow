"""Playback and cancellation at the boundary between two serial rechecks."""

from collections import Counter
import threading

import pytest

from backend.tests.test_channel_window import _released, _setup
from backend.tests.test_full_check_overlap import batch as batch


def _two_rechecks(batch, monkeypatch, transition):
    # One slot per provider. The common provider 2 forces a partial handoff
    # even with a two-channel window. Its second stream must wait for A.
    _setup(batch, [[1, 2], [3, 4, 2]], workers=2)
    batch.service.config.config['stream_analysis']['bitrate_recheck_enabled'] = True
    initial = threading.Barrier(2, timeout=4)
    analyze = batch.service._checker_analyze_stream
    merge = batch.service._merge_deferred_bitrate_recheck
    retries = []

    def measure(stream_id, **kwargs):
        basis = stream_id in (11, 12) and kwargs['defer_missing_bitrate_retry']
        if basis:
            initial.wait()
        result = analyze(stream_id, **kwargs)
        result['status'] = 'OK'
        if basis:
            result.update(bitrate_kbps=None, measurement_incomplete=True,
                          measurement_incomplete_reason='missing_bitrate', bitrate_recheck_required=True)
        return result

    def complete(row, result):
        outcome = merge(row, result)
        retries.append(row['stream_id'])
        transition(row['stream_id'])
        return outcome

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', measure)
    monkeypatch.setattr(batch.service, '_merge_deferred_bitrate_recheck', complete)
    return retries


@pytest.mark.parametrize('width', [2, 4])
@pytest.mark.parametrize('guard', ['login', 'source'])
def test_second_recheck_refreshes_playback_before_lending_slots(batch, monkeypatch, width, guard):
    together = threading.Barrier(2, timeout=4)
    occupied = set()

    def usage(aid):
        if aid not in occupied:
            return {}
        return {100 + aid: dict(active_streams=1, real_viewers=1, real_viewer_streams=1, shadow_watchers=0)}

    def transition(sid):
        occupied.clear()
        if sid == 11:
            if guard == 'login':
                occupied.add(3)
            else:
                # Another channel is playing the same source.
                batch.udi.get_playing_stream_ids.return_value = {21}
        else:
            batch.udi.get_playing_stream_ids.return_value = set()

    retries = _two_rechecks(batch, monkeypatch, transition)
    batch.udi.get_active_stream_context_per_profile.side_effect = usage

    def coordinate(sid):
        if sid in (11, 12) and not retries:
            # Viewers arrive after window planning. Provider 4 becomes
            # free only once the first recheck has been merged.
            occupied.update((3, 4))
        elif sid == 12:
            together.wait()
        elif sid == 22:
            assert retries == [11]
            assert not batch.commits
            together.wait()
        elif sid in (21, 23):
            assert retries == [11, 12]

    batch.hook = coordinate
    results = batch.run(allow_channel_overlap=True, channel_overlap_limit=width)
    assert retries == [11, 12]
    assert Counter(row[0] for row in batch.calls) == {11: 2, 12: 2, 21: 1, 22: 1, 23: 1}
    assert results[2]['overlap_streams'] == 1
    assert batch.commits == [1, 2] and batch.stats == [2, 3]
    assert batch.writes == [(1, [12, 11]), (2, [22, 21, 23])]
    assert batch.peak == 2
    _released()


@pytest.mark.parametrize('width', [2, 4])
@pytest.mark.parametrize('when', ['between', 'during'])
def test_abort_at_second_recheck_never_commits_spare_results(batch, monkeypatch, width, when):
    abort = batch.service.abort_current_check.set
    together = threading.Barrier(2, timeout=4, action=abort)

    def transition(sid):
        batch.udi.get_playing_stream_ids.return_value = set()
        if when == 'between':
            abort()

    retries = _two_rechecks(batch, monkeypatch, transition)

    def coordinate(sid):
        if not retries:
            batch.udi.get_playing_stream_ids.return_value = {21, 22}
        else:
            assert when == 'during' and sid in (12, 21)
            together.wait()

    batch.hook = coordinate
    results = batch.run(allow_channel_overlap=True, channel_overlap_limit=width)
    assert retries == [11]
    expected = [11, 12, 11] + ([12, 21] if when == 'during' else [])
    assert Counter(row[0] for row in batch.calls) == Counter(expected)
    assert list(results) == [1] and results[1]['aborted']
    assert not batch.writes and not batch.commits and not batch.stats
    assert not batch.service.get_status()['queue']['active_channels']
    _released()


def test_carried_probe_releases_provider_after_successful_regular_retry(batch, monkeypatch):
    # B21 starts during A, loses its slot during B and finishes normally
    # on the regular pass. Its provider can now advance C during B22's retry.
    ids = _setup(batch, [[1], [2, 3], [2]], workers=2)
    batch.service.config.config['stream_analysis']['bitrate_recheck_enabled'] = True
    analyze = batch.service._checker_analyze_stream
    basis = threading.Barrier(2, timeout=3)
    handoff = threading.Barrier(2, timeout=3)
    together = threading.Barrier(2, timeout=3)
    counts = Counter()

    def coordinate(sid):
        counts[sid] += 1
        if sid == 11:
            basis.wait()
        elif sid == 21 and counts[sid] == 1:
            basis.wait()
            handoff.wait()
        elif sid == 22 and counts[sid] == 1:
            handoff.wait()
        elif sid in (22, 31):
            assert batch.commits == [1] and counts[21] == 2
            together.wait()

    def measure(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id == 21 and counts[21] == 1:
            return dict(result, preempted=True)
        if stream_id == 22 and counts[22] == 1:
            return dict(result, status='OK', bitrate_kbps=None, bitrate_recheck_required=True)
        return result

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', measure)
    batch.hook = coordinate
    results = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=3)
    assert counts == {11: 1, 21: 2, 22: 2, 31: 1}
    assert results[3]['overlap_streams'] == 1
    assert batch.commits == [1, 2, 3] and batch.stats == [1, 2, 1]
    _released()
