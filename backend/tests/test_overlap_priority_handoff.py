"""A real queue insertion between B and C, with synthetic probe callbacks."""

from collections import Counter
import threading
import time
from unittest.mock import Mock

import pytest

from apps.stream.checker.probe_handoff import ProbeHandoff
from apps.stream.teamarr_preflight_service import TeamarrPreflightService
from backend.tests.test_channel_window import _released, _setup
from backend.tests.test_full_check_overlap import batch  # noqa: F401


@pytest.fixture
def priority(batch, monkeypatch):
    # D42 cannot borrow A's only slot. C and D41 finish early.
    _setup(batch, [[1], [2], [3, 4], [5, 1], [6]], workers=5)
    confirmed = set()
    ready = threading.Event()
    finish = ProbeHandoff.finish

    def observe(self, result):
        finish(self, result)
        confirmed.add(result['stream_id'])
        if confirmed == {21, 31, 32, 41}:
            ready.set()

    def wait(sid):
        if sid == 11:
            assert ready.wait(4)

    monkeypatch.setattr(ProbeHandoff, 'finish', observe)
    batch.hook = wait
    queue = batch.service.check_queue
    # Restore the real terminal token guard for the inserted queue entry.
    monkeypatch.setattr(queue, 'mark_completed', type(queue).mark_completed.__get__(queue))
    connector = TeamarrPreflightService.__new__(TeamarrPreflightService)
    connector.get_config = Mock(return_value={'enabled': True})
    connector.clock = lambda: 10
    connector._record_event = Mock()
    connector._clear_attempted = Mock()
    monkeypatch.setattr('apps.stream.teamarr_preflight_service.get_teamarr_preflight_service', lambda: connector)
    batch.connector = connector
    validate = connector.validate_queued_check
    batch.boundaries = []

    def run(*, event_channel=5, outcome='completed', change=None):
        def checkpoint(cid, result):
            batch.commits.append(cid)
            if cid == 1:
                assert queue.add_channel(event_channel, priority=100, metadata={
                    'source': 'teamarr_preflight', 'trigger_bucket': '3m', 'attempted_key': 'game',
                    'event': {'event_date': '1970-01-01T00:00:20Z', 'dispatcharr_channel_id': event_channel},
                    'expires_at': 10 if outcome == 'expired' else 20,
                })

        def validate_at_boundary(metadata):
            _released()
            state = batch.service.get_status()['queue']
            batch.boundaries.append((list(batch.commits), state['active_channels'], state['in_progress']))
            if change:
                change()
            if outcome == 'expired':
                return validate(metadata)
            return None

        def priority_check(cid, **kwargs):
            assert kwargs['run_mode'] == 'teamarr_preflight'
            if outcome == 'deferred':
                return {'success': True, 'skipped': True, 'reason': 'max_streams_reached'}
            measured = batch.service._check_channel_concurrent(
                cid, forced_profile_id='full', force_check_override=True, skip_batch_changelog=True,
                queue_entry_token=kwargs['_queue_entry_token'], run_mode=kwargs['run_mode'],
            )
            return {'success': bool(measured.get('checked_streams'))}

        connector.validate_queued_check = validate_at_boundary
        monkeypatch.setattr(batch.service, 'check_single_channel', priority_check)
        result = batch.run(ids=(1, 2, 3, 4), allow_channel_overlap=True, channel_overlap_limit=4,
                           checkpoint_callback=checkpoint)
        assert batch.boundaries == [([1, 2], [], 0)]
        assert not queue.in_progress
        _released()
        return result

    return run


@pytest.mark.parametrize('outcome', ['completed', 'expired', 'deferred'])
def test_priority_preserves_confirmed_results_without_reservations(batch, priority, outcome):
    result = priority(outcome=outcome, event_channel=5 if outcome == 'completed' else 3)
    assert batch.commits == [1, 2, 3, 4]
    assert [result[i].get('overlap_streams', 0) for i in batch.commits] == [0, 1, 2, 1]
    assert {r['stream_id'] for r in result[3]['checked_streams']} == {31, 32}
    assert {r['stream_id'] for r in result[4]['checked_streams']} == {41, 42}
    expected = [11, 21, 31, 32, 41, 42] + ([51] if outcome == 'completed' else [])
    assert Counter(row[0] for row in batch.calls) == Counter(expected)
    assert batch.calls[-1][0] == 42
    kind, _, details = batch.connector._record_event.call_args.args
    if outcome == 'expired':
        assert (kind, details['reason']) == ('preflight_skipped', 'preflight_expired')
    elif outcome == 'deferred':
        assert (kind, details['reason']) == ('preflight_deferred', 'max_streams_reached')
        batch.connector._clear_attempted.assert_called_once_with('game')
    else:
        assert kind == 'preflight_completed'


@pytest.mark.parametrize('kind', ['profile', 'plan', 'source', 'route', 'assignment'])
def test_changed_inputs_require_a_fresh_measurement(batch, priority, kind):
    def change():
        if kind == 'profile':
            batch.profile['stream_checking']['min_bitrate'] += 10
        elif kind == 'plan':
            batch.service.config.config['stream_analysis']['ffmpeg_duration'] = 7
        elif kind == 'source':
            batch.streams[31]['url'] += '?new=1'
        elif kind == 'route':
            batch.accounts[3]['profiles'][0]['max_streams'] += 1
        elif kind == 'assignment':
            batch.channels[3]['streams'] = [31]

    results = priority(change=change)
    assert batch.commits == [1, 2, 3, 4]
    assert {row['stream_id'] for row in results[3]['checked_streams']} == set(batch.channels[3]['streams'])
    calls = Counter(row[0] for row in batch.calls)
    assert calls[31] == 2 and calls[32] == (1 if kind == 'assignment' else 2)
    assert calls[41] == (2 if kind in {'profile', 'plan'} else 1)
    assert calls[42] == calls[51] == 1


@pytest.mark.parametrize('shared', [False, True])
def test_fresh_priority_measurements_are_never_overwritten_by_older_probes(batch, priority, shared):
    if shared:
        batch.channels[5]['streams'] = [31]
    result = priority(event_channel=5 if shared else 3)
    assert batch.commits == [1, 2, 3, 4]
    calls = Counter(row[0] for row in batch.calls)
    assert calls[31] == 3 and calls[32] == (1 if shared else 3)
    assert result[3].get('overlap_streams', 0) == int(shared)
    assert result[4]['overlap_streams'] == 1


@pytest.mark.parametrize('late', [False, True])
def test_viewer_during_interruption_or_missing_probe_protects_early_measurement(batch, priority, late):
    batch.profile['stream_checking']['remove_dead_streams'] = True
    before = batch.hook

    def viewer():
        batch.udi.get_playing_stream_ids.return_value = {41}

    def probe(sid):
        before(sid)
        if sid == (42 if late else 51):
            viewer()

    batch.hook = probe
    result = priority()
    assert [row['stream_id'] for row in result[4]['checked_streams']] == [42]
    assert [(row['id'], row['skip_reason']) for row in result[4]['skipped_streams']] == [
        (41, 'active_viewer_protected'),
    ]
    assert result[4]['overlap_streams'] == 0
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 32, 41, 42, 51])
    batch.service.dead_streams_tracker.mark_as_dead.assert_not_called()


@pytest.mark.parametrize('stop', ['pause', 'abort'])
def test_interrupted_queue_drain_cannot_publish_or_resume_parked_results(batch, priority, stop):
    def interrupt():
        if stop == 'pause':
            batch.stop.set()
        else:
            batch.service.abort_current_check.set()

    result = priority(change=interrupt, outcome='expired')
    assert list(result) == batch.commits == [1, 2]
    assert batch.stats == [1, 1]
    batch.stop.clear()
    batch.run(ids=(3, 4), allow_channel_overlap=True, channel_overlap_limit=4)
    assert batch.commits == [1, 2, 3, 4]
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 32, 41, 31, 32, 41, 42])
    _released()


def test_last_callbacks_share_one_deadline_before_the_priority_check(batch, priority, monkeypatch):
    """C31 and D41 have finished reading but neither has reported at the cutover."""
    ready = {sid: threading.Event() for sid in (21, 31, 32, 41)}
    publish = {sid: threading.Event() for sid in (31, 41)}
    deadlines = {}
    waits = {}
    clock = Mock(time=time.time)
    clock.monotonic.return_value = 10.0
    monkeypatch.setattr('apps.stream.checker.channel_window.time', clock)
    monkeypatch.setattr('apps.stream.checker.probe_handoff.time', clock)
    analyze = batch.service._checker_analyze_stream
    finish = ProbeHandoff.finish
    wait = ProbeHandoff.wait_for_results

    def completed(self, result):
        finish(self, result)
        ready[result['stream_id']].set()

    def probe(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id in publish:
            ready[stream_id].set()
            if not publish[stream_id].wait(4) or kwargs['preempt_check']():
                return {'stream_id': stream_id, 'preempted': True}
        return result

    def hold_first(sid):
        if sid == 11:
            assert all(event.wait(4) for event in ready.values())

    def transition(self, deadline):
        sid, = self.claimed() & publish.keys()
        assert not self._cancel.is_set()
        deadlines[sid] = deadline
        settled = self._settled.wait

        def finish_during_wait(timeout):
            waits[sid] = timeout
            publish[sid].set()
            # Simulate the scheduling delay without a wall-clock assertion.
            clock.monotonic.return_value += 0.125
            return settled(4)

        monkeypatch.setattr(self._settled, 'wait', finish_during_wait)
        wait(self, deadline)
        assert sid in {row['stream_id'] for row in self.completed_results()}

    monkeypatch.setattr(ProbeHandoff, 'finish', completed)
    monkeypatch.setattr(ProbeHandoff, 'wait_for_results', transition)
    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', probe)
    batch.hook = hold_first
    result = priority()
    assert deadlines == {31: 10.25, 41: 10.25}
    assert waits == {31: 0.25, 41: 0.125}
    assert batch.commits == [1, 2, 3, 4]
    assert [result[i]['overlap_streams'] for i in [3, 4]] == [2, 1]
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 32, 41, 42, 51])


def test_settled_probes_never_wait_out_the_priority_budget(monkeypatch):
    handoff = ProbeHandoff({'capacity_transition_lock': threading.RLock()}, 2, 2, threading.Event())
    waiting = Mock(side_effect=AssertionError('unexpected wait after the last callback'))
    monkeypatch.setattr(handoff._settled, 'wait', waiting)
    try:
        deadline = time.monotonic() + 0.25
        handoff.wait_for_results(deadline)
        handoff.start({'id': 31}, None)
        handoff.finish({'stream_id': 31})
        handoff.wait_for_results(deadline)
        handoff.start({'id': 32}, None)
        handoff.release(32)
        handoff.wait_for_results(deadline)
        waiting.assert_not_called()
    finally:
        handoff.drain(cancel=True)


def test_withdrawn_worker_releases_its_login_and_is_retried_after_the_game(batch, priority, monkeypatch):
    """A started but unconfirmed attempt is not a measurement."""
    stopped = threading.Event()
    entered = threading.Event()
    ready = threading.Event()
    confirmed = set()
    start = ProbeHandoff.start
    finish = ProbeHandoff.finish
    analyze = batch.service._checker_analyze_stream
    withdraw = []

    def started(self, stream, profile):
        start(self, stream, profile)
        if stream['id'] == 41:
            withdraw.append(self._cancel)

    def completed(self, result):
        finish(self, result)
        confirmed.add(result['stream_id'])
        if confirmed == {21, 31, 32}:
            ready.set()

    def probe(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id == 41 and not entered.is_set():
            entered.set()
            if withdraw[0].wait(4) and kwargs['preempt_check']():
                stopped.set()
                return {'stream_id': 41, 'preempted': True}
        return result

    def hold_first(sid):
        if sid == 11:
            assert entered.wait(4) and ready.wait(4)
        if sid == 51:
            assert stopped.is_set()

    monkeypatch.setattr(ProbeHandoff, 'start', started)
    monkeypatch.setattr(ProbeHandoff, 'finish', completed)
    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', probe)
    batch.hook = hold_first
    result = priority()
    assert stopped.is_set()
    assert batch.commits == [1, 2, 3, 4]
    assert result[3]['overlap_streams'] == 2
    assert result[4].get('overlap_streams', 0) == 0
    assert Counter(row[0] for row in batch.calls) == Counter([11, 21, 31, 32, 41, 51, 41, 42])
    assert sorted(row[0] for row in batch.calls[-2:]) == [41, 42]


@pytest.mark.parametrize('unknown_playback', [False, True])
def test_a_measured_timeout_is_only_classified_on_validated_takeover(
    batch, priority, monkeypatch, unknown_playback,
):
    analyze = batch.service._checker_analyze_stream
    tracker = batch.service.dead_streams_tracker

    def probe(stream_id, **kwargs):
        result = analyze(stream_id, **kwargs)
        if stream_id == 31:
            result.update(status='Timeout', resolution='0x0', bitrate_kbps=0, fps=0)
        return result

    def change():
        tracker.mark_as_dead.assert_not_called()
        if unknown_playback:
            batch.udi.get_playing_stream_ids.return_value = None

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', probe)
    result = priority(change=change)
    assert batch.commits == [1, 2, 3, 4]
    assert Counter(row[0] for row in batch.calls)[31] == 1
    if unknown_playback:
        tracker.mark_as_dead.assert_not_called()
        assert result[3]['planned_skipped_count'] == 2
    else:
        assert result[3]['dead_streams_count'] == 1
        tracker.mark_as_dead.assert_called_once()
        assert tracker.mark_as_dead.call_args.args[1] == 31
