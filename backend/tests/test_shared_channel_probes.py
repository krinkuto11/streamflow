"""Exercise partial prefetch with real scheduling and deterministic, synthetic probes."""
from collections import Counter
import threading

import pytest

from apps.automation.full_check import project
from apps.automation.run_timings import RunTimings
from apps.stream.concurrent_stream_limiter import get_account_limiter
from backend.tests.test_full_check_overlap import batch, _outcomes  # noqa: F401


def _shared(batch):
    for sid, aid in ((12, 2), (21, 1)):
        batch.streams[sid].update(m3u_account_id=aid, url=f'https://test.invalid/live/u{aid}/test/{sid}')
    for aid, account in batch.accounts.items():
        account['profiles'][0].update(max_streams=1, search_pattern='^(.*)$', replace_pattern='$1')
        account['profiles'].append(dict(
            id=aid + 40, is_active=True, is_default=False, max_streams=1,
            search_pattern=f'/u{aid}/', replace_pattern=f'/backup{aid}/',
        ))
    batch.udi.apply_profile_url_transformation.side_effect = lambda row, profile: (
        row['url'] if profile['is_default'] else
        row['url'].replace(profile['search_pattern'], profile['replace_pattern'])
    )
    batch.service.config.config['concurrent_streams']['global_limit'] = 2


@pytest.mark.parametrize('status,allowed,expected', [
    ('OK', False, False), ('OK', True, True), ('blank', True, True),
    ('freeze', True, True), ('Error', True, False),
])
def test_only_actual_bitrate_rechecks_require_spare_slots_back(batch, status, allowed, expected):
    row = dict(status=status, bitrate_recheck_required=True, _allow_bitrate_recheck=allowed)
    assert batch.service._needs_bitrate_recheck(row, not allowed) is expected
    assert not batch.service._needs_bitrate_recheck(dict(row, provider_limit_skipped=True), True)
    assert not batch.service._needs_bitrate_recheck(dict(row, bitrate_kbps=4000), True)


def _coordinate(batch, action=None):
    # These handoff cases need exactly one eligible early source. Otherwise
    # a free second login can also start 22 as soon as 21 returns.
    batch.udi.check_stream_can_run.side_effect = lambda row: (row['id'] != 22 or bool(batch.commits), None)
    primary = threading.Barrier(2, timeout=4)
    shared = threading.Barrier(2, timeout=4, action=action)
    seen = set()

    def probe(sid):
        if sid in (11, 12):
            primary.wait()
        if sid in (12, 21) and sid not in seen:
            seen.add(sid)
            shared.wait()

    batch.hook = probe


@pytest.mark.parametrize('manual', [True, False])
def test_one_freed_account_carries_one_result_without_changing_scores_or_writes(batch, manual):
    _shared(batch)
    reference = batch.run(force_check=manual)
    calls, writes = sorted(batch.calls), list(batch.writes)
    batch.calls.clear()
    batch.writes.clear()
    batch.commits.clear()
    batch.groups.clear()
    _coordinate(batch)
    results = batch.run(force_check=manual, allow_channel_overlap=True)
    assert batch.groups == [[11, 12], [22]]
    assert sorted(batch.calls) == calls
    assert _outcomes(results) == _outcomes(reference)
    assert batch.writes == writes == [(1, [12, 11]), (2, [22, 21])]
    assert batch.stats == [2, 2, 2, 2]
    assert batch.commits == [1, 2] and batch.peak == 2
    assert batch.status[-1]['analyzed_streams_count'] == 4
    assert all(get_account_limiter().get_available_slots(i) == 2 for i in (1, 2))
    assert 'overlap_pairs' not in reference[1] and 'overlap_pairs' not in results[2]
    timings = RunTimings()
    for cid, result in results.items():
        timings.add_channel(cid, project(result))
    counts = timings.summary()['counts']
    assert counts['channels'] == 2 and counts['planned_streams_count'] == 4
    assert counts['overlap_admissions'] == counts['overlap_pairs'] == counts['overlap_streams'] == 1


@pytest.mark.parametrize('case', [
    'same_login', 'shared_login', 'unknown_login', 'unknown_profile', 'duplicate_profile',
    'incomplete_rewrite', 'alias', 'conflicting_ids', 'custom', 'source_reused', 'nonfinite', 'collapsed',
])
def test_ambiguous_routes_never_receive_an_early_slot(batch, case):
    _shared(batch)
    backup = batch.accounts[1]['profiles'][1]
    if case == 'same_login':
        backup['replace_pattern'] = '/u1/'
    elif case == 'shared_login':
        backup['replace_pattern'] = '/u2/'
    elif case == 'unknown_login':
        batch.streams[21]['url'] = 'https://test.invalid/path?secret=hidden'
    elif case == 'unknown_profile':
        backup['is_active'] = None
    elif case == 'duplicate_profile':
        backup['id'] = batch.accounts[2]['profiles'][0]['id']
    elif case == 'incomplete_rewrite':
        backup['replace_pattern'] = ''
    elif case == 'alias':
        batch.streams[21]['url'] = 'https://test.invalid/live/different/test/21'
    elif case == 'conflicting_ids':
        batch.streams[21]['m3u_account'] = 2
    elif case == 'custom':
        batch.streams[21]['is_custom'] = True
    elif case == 'source_reused':
        batch.streams[21]['url'] = batch.streams[11]['url']
    elif case == 'nonfinite':
        backup['max_streams'] = 0
    elif case == 'collapsed':
        transform = batch.udi.apply_profile_url_transformation.side_effect
        batch.udi.apply_profile_url_transformation.side_effect = lambda row, profile: (
            'https://test.invalid/live/backup1/test/1' if profile['id'] == 41 else transform(row, profile)
        )
    results = batch.run(allow_channel_overlap=True)
    if case in ('shared_login', 'duplicate_profile', 'conflicting_ids', 'custom', 'source_reused',
                'unknown_profile'):  # A malformed inventory revokes the limiter's authority.
        assert 'overlap_admissions' not in results[1]
    else:
        assert results[1]['overlap_admissions'] == 1
        assert 21 in batch.groups[1]  # Only the independent provider may start early.
    assert all(sid < 20 for sid, *_ in batch.calls[:2])


def test_slow_early_probe_does_not_hold_up_first_checkpoint_or_rest_of_next_channel(batch):
    _shared(batch)
    _coordinate(batch)
    start = batch.hook
    simultaneous = []

    def observe():
        simultaneous.append((list(batch.commits), batch.active, batch.service.get_status()['queue']))

    remaining = threading.Barrier(2, action=observe, timeout=4)

    def probe(sid):
        start(sid)
        if sid in (21, 22):
            remaining.wait()

    batch.hook = probe
    results = batch.run(allow_channel_overlap=True)
    assert results[1]['overlap_pairs'] == 1
    assert results[2]['overlap_streams'] == 1
    assert results[2]['peak_probe_slots'] == batch.peak == 2
    assert batch.commits == [1, 2]
    assert batch.groups == [[11, 12], [22]]
    commits, active, status = simultaneous[0]
    assert commits == [1] and active == 2
    assert status['active_channels'] == [] and status['active_channel_count'] == 1
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 22]
    assert not any(t.name.startswith('next-channel') for t in threading.enumerate())


def test_rewritten_provider_credentials_invalidate_only_early_measurements(batch):
    _shared(batch)

    def update():
        batch.accounts[1]['profiles'][1]['replace_pattern'] = '/alternate/'

    _coordinate(batch, update)
    results = batch.run(allow_channel_overlap=True)
    assert results[1]['overlap_pairs'] == 1
    assert Counter(row[0] for row in batch.calls) == {11: 1, 12: 1, 21: 2, 22: 1}
    assert batch.commits == [1, 2] and batch.stats == [2, 2]


@pytest.mark.parametrize('action', ['pause', 'storage', 'abort', 'edited', 'monitor'])
def test_withdraw_inflight_probe_at_first_checkpoint(batch, monkeypatch, action):
    _shared(batch)
    _coordinate(batch)
    original = batch.service._checker_analyze_stream
    ready = threading.Event()
    cancelled = threading.Event()

    def held(**kwargs):
        result = original(**kwargs)
        if kwargs['stream_id'] == 21:
            ready.set()
            for _ in range(400):
                if batch.service.abort_current_check.is_set() or kwargs['preempt_check']():
                    cancelled.set()
                    return dict(result, preempted=True)
                cancelled.wait(.01)
            batch.errors.append('Never joined spare probe')
        return result

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', held)

    def checkpoint(cid, result):
        assert cid == 1 and ready.wait(2)
        if action == 'pause':
            batch.stop.set()
        elif action == 'storage':
            raise OSError('storage unavailable')
        elif action == 'abort':
            batch.service.abort_current_check.set()
        elif action == 'edited':
            batch.channels[2]['streams'].reverse()
        elif action == 'monitor':
            batch.sessions.is_channel_in_active_session.side_effect = lambda c: c == 2

    if action == 'storage':
        with pytest.raises(OSError, match='storage unavailable'):
            batch.run(allow_channel_overlap=True, checkpoint_callback=checkpoint)
    else:
        results = batch.run(allow_channel_overlap=True, checkpoint_callback=checkpoint)
        if action == 'edited':
            assert results[2]['error'] == 'channel_changed_during_measurement'
        elif action == 'monitor':
            assert results[2]['reason'] == 'in_monitoring_session'
        else:
            assert list(results) == [1]
    assert cancelled.is_set()
    assert batch.stats == [2] and batch.writes == [(1, [12, 11])]
    assert batch.groups == [[11, 12]]
    assert all(get_account_limiter().get_available_slots(i) == 2 for i in (1, 2))
    assert not batch.service._sync_batch_execution_active
    assert not any(t.name.startswith('next-channel') for t in threading.enumerate())


def test_pause_after_regular_second_probe_started_finishes_the_channel_once(batch):
    _shared(batch)
    _coordinate(batch)
    early = batch.hook
    ready = threading.Barrier(2, action=batch.stop.set, timeout=4)

    def probe(sid):
        early(sid)
        if sid in (21, 22):
            ready.wait()

    batch.hook = probe
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert batch.commits == [1, 2] and list(results) == [1, 2]
    assert results[2]['overlap_streams'] == 1
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 22]


def test_overlap_rechecks_viewer_after_an_atomic_authority_refresh(batch, monkeypatch):
    _shared(batch)
    _coordinate(batch)
    original = batch.service._checker_analyze_stream
    limiter = get_account_limiter()
    invalidated = threading.Event()
    checking = threading.Event()
    decisions = []

    def held(**kwargs):
        result = original(**kwargs)
        if kwargs['stream_id'] == 21:
            assert invalidated.wait(3)
            checking.set()
            decisions.append(kwargs['preempt_check']())
        return result

    def fetch():
        if batch.commits == [1] and not limiter.account_inventory_trusted:
            invalidated.set()
            assert checking.wait(3)
        return list(batch.accounts.values())

    monkeypatch.setattr('apps.stream.stream_checker_service.analyze_stream', held)
    batch.udi.get_m3u_accounts.side_effect = fetch
    results = batch.run(allow_channel_overlap=True)
    assert decisions == [False]
    assert batch.commits == [1, 2] and results[2]['overlap_streams'] == 1
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21, 22]


@pytest.mark.parametrize('limit', [0, 1])
def test_smaller_worker_limit_drains_transferred_tasks_before_replacing_semaphore(limit):
    from apps.stream.checker.probe_handoff import ProbeHandoff

    handoff = ProbeHandoff({'capacity_transition_lock': threading.RLock()}, 3, 2, threading.Event())
    old = handoff.options()
    done = old['spare_executor'].submit(lambda: 42)
    handoff.apply_limit(limit)
    assert done.done() and done.result() == 42
    with pytest.raises(RuntimeError):
        old['spare_executor'].submit(lambda: 0)
    slots = handoff.options()['probe_slots']
    assert slots.acquire(blocking=False)
    assert not slots.acquire(blocking=False)
    slots.release()


def test_viewer_appearing_before_second_pass_is_still_protected(batch):
    _shared(batch)

    def playback():
        batch.udi.get_playing_stream_ids.return_value = {22}
        batch.udi.is_channel_active.side_effect = lambda cid: cid == 2
        batch.udi.get_active_stream_ids_for_channel.side_effect = lambda cid: {22} if cid == 2 else set()

    _coordinate(batch, playback)
    results = batch.run(allow_channel_overlap=True)
    assert results[1]['overlap_pairs'] == 1
    assert sorted(row[0] for row in batch.calls) == [11, 12, 21]
    assert batch.commits == [1, 2]
    assert batch.status[-1]['analyzed_streams_count'] == 3


def test_fully_protected_second_channel_discards_early_measurements(batch):
    _shared(batch)

    def protect():
        batch.udi.get_playing_stream_ids.return_value = {21, 22}
        batch.udi.is_channel_active.side_effect = lambda cid: cid == 2
        batch.udi.get_active_stream_ids_for_channel.side_effect = lambda cid: {21, 22} if cid == 2 else set()

    _coordinate(batch, protect)
    results = batch.run(allow_channel_overlap=True)
    assert results[1]['overlap_pairs'] == 1
    assert results[2]['planned_skipped_count'] == 2
    assert results[2]['overlap_streams'] == 0
    # The writer confirms an unchanged assignment without patching it.
    assert batch.writes == [(1, [12, 11]), (2, [21, 22])]
    assert batch.stats == [2]
    assert batch.status[-1]['analyzed_streams_count'] == 2


def test_new_pause_never_turns_a_pending_source_into_a_failure(batch):
    _shared(batch)
    batch.hook = lambda sid: batch.stop.set() if sid == 11 else None
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert results[1]['overlap_admissions'] == 1 and results[1]['overlap_pairs'] == 0
    assert results[1]['overlap_streams'] == 0
    assert batch.commits == [1]
    assert batch.status[-1]['queued_streams_count'] == 4
    assert sorted(row[0] for row in batch.calls) == [11, 12]
    assert not batch.service.get_status()['queue']['active_channels']


@pytest.mark.parametrize('case', ['viewer', 'missing_profiles', 'unavailable'])
def test_last_minute_playback_or_uncertain_authority_never_opens_spare_probe(batch, case):
    from apps.stream.checker.spare_capacity import spare_candidates
    from apps.stream.spare_probes import source_is_idle
    from unittest.mock import Mock

    _shared(batch)
    if case == 'missing_profiles':
        batch.accounts[1]['profiles'] = []
        limiter = Mock(get_available_slots=Mock(return_value=2))
        limiter._resolve_profile_stream_url.side_effect = lambda row, profile: (
            True, batch.udi.apply_profile_url_transformation(row, profile=profile), ''
        )
        candidates = spare_candidates(batch.udi, limiter, [batch.streams[i] for i in (11, 12)],
                                      [batch.streams[i] for i in (21, 22)])
        assert [row['id'] for row in candidates] == [22]
        return
    if case == 'viewer':
        batch.udi.get_playing_stream_ids.return_value = {21}
    else:
        batch.udi.get_playing_stream_ids.side_effect = RuntimeError('unavailable')
    assert not source_is_idle(batch.udi, 21)
