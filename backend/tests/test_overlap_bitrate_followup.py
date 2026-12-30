"""Synthetic analyzer, real channel scheduling, profile reservations and bitrate retry."""

from collections import Counter, defaultdict
import threading

import pytest

from apps.stream.checker.overlap_progress import OverlapProgress
from apps.stream.concurrent_stream_limiter import get_account_limiter
from backend.tests.test_channel_window import _released, _setup
from backend.tests.test_full_check_overlap import _outcomes, batch as batch
from backend.tests.test_shared_channel_probes import _shared


@pytest.mark.parametrize('already_running', [True, False], ids=['keep-running', 'start-during-recheck'])
@pytest.mark.parametrize('width', [2, 4])
def test_independent_provider_can_measure_during_bitrate_recheck(batch, monkeypatch, already_running, width):
    # A = 11,12 and B = 21,22. The final digit identifies the provider.
    _shared(batch)
    scope = 'a' * 64
    monkeypatch.setattr('apps.stream.provider_checks.dispatcharr_scope', lambda: scope)
    batch.service.config.config['stream_analysis'].update(bitrate_recheck_enabled=True, retry_delay=7)
    batch.profile['stream_checking']['provider_overrides'] = {
        'scope': scope,
        'accounts': {'2': dict(mode='custom', ffmpeg_duration=19, timeout=37, retries=2,
                               blank_check_enabled=True, freeze_check_enabled=True)},
    }
    parameters = defaultdict(list)
    calls = []
    snapshots = []
    first_finished = threading.Event()
    second_started = threading.Event()
    primary = threading.Barrier(2, timeout=3)
    together = threading.Barrier(
        2, timeout=3,
        action=lambda: snapshots.append(batch.service.get_status()['queue']['active_channels']),
    )

    finish = OverlapProgress.finish

    def observe_finish(self, sid, result=None, *, followup=False):
        finish(self, sid, result, followup=followup)
        if sid == 11 and not followup:
            first_finished.set()

    monkeypatch.setattr(OverlapProgress, 'finish', observe_finish)
    analyze = batch.service._checker_analyze_stream

    def measure(stream_id, **kwargs):
        parameters[stream_id].append({
            k: v for k, v in kwargs.items() if k not in ('stream_url', 'stream_name', 'preempt_check')
        })
        result = analyze(stream_id, **kwargs)
        result['status'] = 'OK'
        if stream_id == 11 and len(parameters[11]) == 1:
            result.update(bitrate_kbps=None, measurement_incomplete=True,
                          measurement_incomplete_reason='missing_bitrate', bitrate_recheck_required=True)
        return result

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', measure)

    def coordinate(sid):
        if sid == 11 and len(parameters[11]) == 2:
            calls.append('recheck')
            together.wait()
            calls.append('rechecked')
        elif sid in (11, 12):
            primary.wait()
            if already_running and sid == 11:
                # A2 frees its slot while A1 still has a basis measurement.
                assert second_started.wait(3)
            if not already_running and sid == 12:
                # A1 finishes first. Its own provider is needed for the retry.
                assert first_finished.wait(3)
        elif sid == 22:
            # Admission order is stable even if the two analyzer threads
            # enter their hooks in a different order after the retry starts.
            assert first_finished.is_set() == (not already_running)
            second_started.set()
            together.wait()
        elif sid == 21:
            calls.append('B1')

    batch.hook = coordinate
    results = batch.run(allow_channel_overlap=True, channel_overlap_limit=width)

    assert Counter(row[0] for row in batch.calls) == {11: 2, 12: 1, 21: 1, 22: 1}
    assert calls == ['recheck', 'rechecked', 'B1']
    assert batch.peak == 2
    assert parameters[22] == parameters[12]
    assert parameters[21] == [parameters[11][0]]
    assert parameters[22][0]['ffmpeg_duration'] == 19 and parameters[22][0]['retries'] == 2
    assert parameters[22][0]['blank_check_enabled'] and parameters[22][0]['freeze_check_enabled']
    assert parameters[11][1]['retries'] == 0 and not parameters[11][1]['defer_missing_bitrate_retry']

    (first, second), = snapshots
    assert (first['phase'], first['running'], first['finished']) == ('rechecking', 1, 1)
    assert (second['phase'], second['running'], second['pending']) == ('measuring', 1, 1)
    assert first['accounts'][0]['account_id'] == 1 and second['accounts'][0]['account_id'] == 2
    assert results[1]['overlap_pairs'] == results[2]['overlap_streams'] == 1
    recovered = next(row for row in results[1]['checked_streams'] if row['stream_id'] == 11)
    assert recovered['bitrate_recheck_outcome'] == 'recovered'
    assert batch.commits == [1, 2] and batch.stats == [2, 2]
    assert batch.writes == [(1, [12, 11]), (2, [22, 21])]
    assert batch.status[-1]['analyzed_streams_count'] == 4
    assert not batch.service.get_status()['queue']['active_channels']
    assert all(get_account_limiter().get_available_slots(i) == 2 for i in (1, 2))


@pytest.mark.parametrize('width', [2, 3, 4])
def test_only_lend_a_provider_after_its_last_pending_retry(batch, monkeypatch, width):
    # Four serial retries on A, in provider order 1, 1, 2, 2. B must
    # start during retry 3 and survive the transition to retry 4.
    ids = _setup(batch, [[1, 1, 2, 2]] + [[1]] * (width - 1), workers=2)
    batch.service.config.config['stream_analysis']['bitrate_recheck_enabled'] = True
    analyze = batch.service._checker_analyze_stream
    retries = []
    together = threading.Barrier(2, timeout=3)
    fourth = threading.Barrier(2, timeout=3)
    last = threading.Event()
    overlap = False

    def measure(stream_id, **kwargs):
        primary = stream_id < 20
        retry = primary and not kwargs['defer_missing_bitrate_retry']
        if retry:
            retries.append(stream_id)
        result = analyze(stream_id, **kwargs)
        result['status'] = 'OK'
        if primary and not retry:
            result.update(bitrate_kbps=None, measurement_incomplete=True,
                          measurement_incomplete_reason='missing_bitrate', bitrate_recheck_required=True)
        return result

    def coordinate(sid):
        if not overlap:
            return
        if sid == 13 and retries == [11, 12, 13]:
            together.wait()
        elif sid == 14 and len(retries) == 4:
            fourth.wait()
            assert last.wait(3)
        elif sid == 21:
            together.wait()
            assert retries in ([11, 12, 13], [11, 12, 13, 14])
            fourth.wait()
        if sid == width * 10 + 1:
            last.set()

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', measure)
    batch.hook = coordinate
    reference = batch.run(ids=ids)
    expected_writes = list(batch.writes)
    expected_calls = Counter(batch.calls)
    retries.clear()
    batch.calls.clear()
    batch.writes.clear()
    batch.commits.clear()
    overlap = True
    result = batch.run(ids=ids, allow_channel_overlap=True, channel_overlap_limit=width)

    assert retries == [11, 12, 13, 14]
    assert Counter(batch.calls) == expected_calls
    assert _outcomes(result) == _outcomes(reference)
    assert batch.writes == expected_writes and batch.commits == list(ids)
    assert batch.peak == 2
    assert all(result[cid]['overlap_streams'] == 1 for cid in ids[1:])
    _released()


def test_interleaved_retries_keep_providers_with_outstanding_work_reserved(batch, monkeypatch):
    _setup(batch, [[1, 2, 1, 2], [1]], workers=2)
    batch.service.config.config['stream_analysis']['bitrate_recheck_enabled'] = True
    analyze = batch.service._checker_analyze_stream
    finished = []
    together = threading.Barrier(2, timeout=3)
    merge = batch.service._merge_deferred_bitrate_recheck

    def complete(row, result):
        finished.append(row['stream_id'])
        return merge(row, result)

    def measure(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id < 20 and kwargs['defer_missing_bitrate_retry']:
            return dict(result, status='OK', bitrate_kbps=None, bitrate_recheck_required=True)
        return result

    def coordinate(sid):
        if sid == 21 or (sid == 14 and finished):
            assert finished == [11, 12, 13]
            together.wait()

    monkeypatch.setattr(batch.service, '_merge_deferred_bitrate_recheck', complete)
    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', measure)
    batch.hook = coordinate
    result = batch.run(allow_channel_overlap=True, channel_overlap_limit=4)
    assert finished == [11, 12, 13, 14]
    assert result[2]['overlap_streams'] == 1
    assert Counter(row[0] for row in batch.calls) == {11: 2, 12: 2, 13: 2, 14: 2, 21: 1}
    _released()
