"""Use the real checker, scheduler and reservation ledger with a synthetic analyzer."""

import threading
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.stream import concurrent_stream_limiter as limits
from apps.stream import stream_checker_service as facade
from apps.stream.stream_checker_components import StreamCheckerProgress


@pytest.fixture
def batch(monkeypatch):
    channels = {
        cid: dict(id=cid, uuid=f'channel-{cid}', streams=[cid * 10 + 1, cid * 10 + 2], name=f'Channel {cid}')
        for cid in (1, 2, 3)
    }
    accounts = {
        cid: dict(id=cid, name=f'Provider {cid}', is_active=True, max_streams=2, profiles=[
            dict(id=cid + 20, is_active=True, is_default=True, max_streams=2),
        ]) for cid in channels
    }
    streams = {
        sid: dict(id=sid, name=f'Feed {sid}', url=f'https://test.invalid/live/u{cid}/test/{sid}',
                  m3u_account_id=cid, stream_stats={})
        for cid, channel in channels.items() for sid in channel['streams']
    }
    selected = {cid: 'full' for cid in channels}
    profile = {'id': 'full', 'name': 'Standard', 'stream_checking': {
        'enabled': True, 'remove_dead_streams': False, 'min_bitrate': 500, 'stream_limit': 0,
        'provider_stream_limit': 0, 'm3u_priority_mode': 'quality', 'grace_period': False,
    }}
    udi = Mock()
    udi.get_channel_by_id.side_effect = channels.get
    udi.get_stream_by_id.side_effect = streams.get
    udi.fetcher.fetch_channel_by_id.side_effect = channels.get
    udi.get_valid_stream_ids.return_value = set(streams)
    udi.get_m3u_accounts.return_value = list(accounts.values())
    udi.get_m3u_account_by_id.side_effect = accounts.get
    udi.refresh_channel_metadata.return_value = {'success': True, 'changed_stream_ids': []}
    udi.get_active_stream_context_per_profile.return_value = {}
    udi.get_active_streams_count_per_profile.return_value = {}
    udi.get_active_streams_for_account.return_value = 0
    udi.get_active_stream_ids_for_channel.return_value = set()
    udi.get_playing_stream_ids.return_value = set()
    udi.is_channel_active.return_value = False
    udi.check_stream_can_run.return_value = (True, None)
    udi.apply_profile_url_transformation.side_effect = lambda row, profile=None: row['url']
    sessions = Mock(is_channel_in_active_session=Mock(return_value=False))
    automation = Mock(get_profile=Mock(side_effect=lambda pid: dict(profile, id=pid)))
    monkeypatch.setattr('apps.udi.get_udi_manager', lambda: udi)
    monkeypatch.setattr(facade, 'get_udi_manager', lambda: udi)
    monkeypatch.setattr(facade, 'get_session_manager', lambda: sessions)
    monkeypatch.setattr(facade, 'get_automation_config_manager', lambda: automation)
    monkeypatch.setattr(facade, '_get_base_url', lambda: 'https://test.invalid')
    monkeypatch.setattr(facade, 'fetch_channel_streams',
                        lambda cid: [streams[sid] for sid in channels[cid]['streams']])
    monkeypatch.setattr(facade.StreamCheckerService, '_refresh_hardware_acceleration_diagnostics', Mock())
    monkeypatch.setattr(limits, '_account_limiter', limits.AccountStreamLimiter(udi))
    monkeypatch.setattr(limits, '_smart_scheduler', None)
    service = facade.StreamCheckerService()
    service.progress = StreamCheckerProgress(persist=False)
    service.config.config['concurrent_streams'].update(
        enabled=True, global_limit=4, stagger_delay=0, provider_wait_timeout=0.1,
    )
    service.config.config.setdefault('batch_operations', {}).update(enabled=True, verify_updates=False)
    service.update_tracker = Mock(updates={'channels': {}})
    service.dead_streams_tracker = Mock(is_dead=Mock(return_value=False))
    service.check_queue.mark_completed = Mock(return_value=True)
    service._require_quality_check_connectivity = Mock(return_value=None)
    service._apply_channel_visibility_after_check = Mock(return_value={'action': 'unchanged', 'changed': False})
    service._build_external_stale_diagnostics = Mock(return_value={})

    fixture = SimpleNamespace(service=service, channels=channels, accounts=accounts, streams=streams,
                              selected=selected, profile=profile, sessions=sessions, udi=udi,
                              barrier=None, hook=None, active=0, peak=0, errors=[], calls=[],
                              writes=[], stats=[], commits=[], status=[], groups=[], stop=threading.Event())
    lock = threading.Lock()
    schedule = limits.SmartStreamScheduler.check_streams_with_limits

    def observe(scheduler, **options):
        fixture.groups.append([row['id'] for row in options['streams']])
        return schedule(scheduler, **options)

    monkeypatch.setattr(limits.SmartStreamScheduler, 'check_streams_with_limits', observe)

    def analyze(stream_id, **params):
        with lock:
            fixture.calls.append((stream_id, params['ffmpeg_duration'], params['timeout']))
            fixture.active += 1
            fixture.peak = max(fixture.peak, fixture.active)
        try:
            if fixture.hook:
                fixture.hook(stream_id)
            if fixture.barrier:
                fixture.barrier.wait(timeout=3)
            return dict(stream_id=stream_id, stream_name=f'Feed {stream_id}', stream_url=params['stream_url'],
                        resolution='1920x1080', video_codec='h264', audio_codec='aac', fps=50,
                        bitrate_kbps=4000 if stream_id % 2 else 7500)
        except Exception as exc:
            fixture.errors.append(exc)
            raise
        finally:
            with lock:
                fixture.active -= 1

    def write(cid, ordered, **options):
        assert options['expected_current_stream_ids'] == channels[cid]['streams']
        fixture.writes.append((cid, ordered))
        return True

    def update_stats(items, **kwargs):
        fixture.stats.append(len(items))
        return len(items), 0

    monkeypatch.setattr(facade, 'analyze_stream', analyze)
    monkeypatch.setattr(facade, 'update_channel_streams', write)
    monkeypatch.setattr(facade, 'batch_update_stream_stats', update_stats)

    def run(ids=(1, 2), **kwargs):
        def checkpoint(cid, result):
            fixture.commits.append(cid)
            fixture.status.append(service.get_status()['queue'])

        result = service.check_channels_synchronously(list(ids), **{
            'run_mode': 'automation_quality_check', 'channel_profile_ids': selected,
            'checkpoint_callback': checkpoint, 'pause_requested': fixture.stop.is_set, **kwargs,
        })
        assert not fixture.errors
        return result

    fixture.run = run
    return fixture


def _outcomes(results):
    return {cid: [(r['stream_id'], r['score'], r['status']) for r in item['checked_streams']]
            for cid, item in results.items()}


@pytest.mark.parametrize('manual', [True, False])
def test_shared_round_preserves_order_scores_and_probe_windows(batch, manual):
    if manual:
        for account in batch.accounts.values():
            account['profiles'][0].update(search_pattern='^(.*)$', replace_pattern='$1')
    batch.barrier = threading.Barrier(2)
    original = batch.run(force_check=manual)
    assert batch.peak == 2 and batch.commits == [1, 2]
    original_calls = sorted(batch.calls)
    original_writes = list(batch.writes)
    batch.calls.clear()
    batch.writes.clear()
    batch.commits.clear()
    batch.barrier = threading.Barrier(4)
    measured = batch.run(force_check=manual, allow_channel_overlap=True)
    assert batch.peak == 4
    assert _outcomes(measured) == _outcomes(original)
    assert sorted(batch.calls) == original_calls
    assert Counter(row[0] for row in batch.calls) == {11: 1, 12: 1, 21: 1, 22: 1}
    assert batch.writes == original_writes == [(1, [12, 11]), (2, [22, 21])]
    assert batch.stats == [2, 2, 2, 2]
    assert batch.commits == [1, 2]
    assert batch.status[-1]['analyzed_streams_count'] == 4
    assert batch.status[-1]['processed_streams_count'] == batch.status[-1]['total_streams_count'] == 4
    limiter = limits.get_account_limiter()
    assert all(limiter.get_available_slots(cid) == 2 for cid in (1, 2))
    assert not any(limiter.profile_checking_counts.values())


@pytest.mark.parametrize('reason', [
    'busy', 'viewer', 'monitored', 'grace', 'mixed_profiles', 'alias', 'rewrite',
    'duplicate', 'malformed', 'same_provider', 'global_cap', 'targeted', 'no_login', 'wrong_mode',
])
def test_ambiguous_or_unavailable_capacity_falls_back_to_serial(batch, reason):
    kwargs = {}
    if reason == 'busy':
        batch.accounts[2]['profiles'][0]['max_streams'] = 1
    elif reason == 'viewer':
        batch.udi.is_channel_active.side_effect = lambda cid: cid == 2
        batch.udi.get_playing_stream_ids.return_value = {21}
        batch.udi.get_active_stream_ids_for_channel.side_effect = lambda cid: {21} if cid == 2 else set()
    elif reason == 'monitored':
        batch.sessions.is_channel_in_active_session.side_effect = lambda cid: cid == 2
    elif reason == 'grace':
        batch.profile['stream_checking']['grace_period'] = True
    elif reason == 'mixed_profiles':
        batch.selected[2] = 'another'
    elif reason == 'alias':
        batch.streams[21]['url'] = 'https://alias.invalid/live/u1/test/212'
    elif reason == 'rewrite':
        batch.accounts[2]['profiles'][0].update(search_pattern='foo', replace_pattern='bar')
    elif reason == 'duplicate':
        batch.channels[2]['streams'] = [11, 22]
    elif reason == 'malformed':
        batch.channels[2]['uuid'] = None
    elif reason == 'same_provider':
        for sid in (21, 22):
            batch.streams[sid]['m3u_account_id'] = 1
    elif reason == 'global_cap':
        batch.service.config.config['concurrent_streams']['global_limit'] = 3
    elif reason == 'targeted':
        kwargs['target_stream_ids'] = {2: [21]}
    elif reason == 'no_login':
        batch.streams[21]['url'] = 'https://test.invalid/no-credentials'
    elif reason == 'wrong_mode':
        kwargs['run_mode'] = 'other'
    results = batch.run(allow_channel_overlap=True, **kwargs)
    assert all(not result.get('error') for result in results.values())
    assert batch.groups[0] == [11, 12]
    assert all(len(group) <= 2 for group in batch.groups)
    assert batch.peak <= 2
    if reason == 'viewer':
        assert 21 not in [row[0] for row in batch.calls]
        assert batch.status[-1]['analyzed_streams_count'] == 3
    elif reason == 'monitored':
        assert batch.commits == [1]
        assert results[2]['reason'] == 'in_monitoring_session'


def test_pause_finishes_only_admitted_pair_and_clears_live_status(batch):
    snapshots = []

    def pause(sid):
        if sid == 11:
            snapshots.append(batch.service.get_status()['queue'])
            batch.stop.set()

    batch.hook = pause
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert list(results) == batch.commits == [1, 2]
    assert batch.groups == [[11, 12, 21, 22]]
    assert snapshots[0]['active_channel_count'] == 2
    assert snapshots[0]['queued'] == 1
    assert snapshots[0]['queued_streams_count'] == 2
    assert snapshots[0]['in_progress_streams_count'] == 4
    assert not batch.service.abort_current_check.is_set()
    assert not batch.service.check_queue.paused
    idle = batch.service.get_status()['queue']
    assert idle['active_channel_count'] == 0 and not idle['channel_overlap_enabled']
    assert idle['eta_window'] is None and not idle['wait_reasons']
    assert not batch.service._sync_batch_history
    assert batch.run() == {}


def test_abort_releases_reservations_without_writes_or_checkpoint(batch):
    batch.hook = lambda _: batch.service.abort_current_check.set()
    results = batch.run(ids=(1, 2, 3), allow_channel_overlap=True)
    assert results[1]['aborted'] and list(results) == [1]
    assert not batch.writes and not batch.commits and not batch.stats
    assert not batch.service._sync_batch_execution_active
    assert not batch.service.check_queue.paused
    assert all(limits.get_account_limiter().get_available_slots(cid) == 2 for cid in (1, 2))


@pytest.mark.parametrize('changed', ['assignment', 'source', 'profile'])
def test_second_channel_changes_after_admission_never_replay_or_write_stale_data(batch, changed):
    def edit(cid, result):
        assert cid == 1
        if changed == 'assignment':
            batch.channels[2]['streams'].reverse()
        elif changed == 'source':
            batch.streams[21]['url'] = 'https://test.invalid/live/replaced/test/21'
        else:
            batch.profile['stream_checking']['min_bitrate'] = 3000

    results = batch.run(allow_channel_overlap=True, checkpoint_callback=edit)
    assert results[2]['success'] is False
    assert results[2]['error'] == 'channel_changed_during_measurement'
    assert batch.stats == [2] and len(batch.writes) == 1 and batch.writes[0][0] == 1
    assert batch.groups == [[11, 12, 21, 22]]


def test_checkpoint_failure_stops_admission_and_releases_queue(batch):
    with pytest.raises(OSError, match='storage'):
        batch.run(checkpoint_callback=Mock(side_effect=OSError('storage')))
    assert batch.groups == [[11, 12]]
    assert not batch.service._sync_batch_execution_active and not batch.service.check_queue.paused


def test_partial_stats_writes_do_not_confirm_for_resume(batch, monkeypatch):
    monkeypatch.setattr(facade, 'batch_update_stream_stats', Mock(side_effect=[(1, 1), (2, 0)]))
    result = batch.run(allow_channel_overlap=True)
    assert result[1]['stats_saved'] is False
    assert batch.commits == [2]


def test_wait_reasons_are_current_distinct_and_never_report_previous_batch(batch):
    def observe(cid, **kwargs):
        batch.service.progress.update(
            channel_id=cid, channel_name='One', status='analyzing', current=0, total=5,
            streams_detail=[
                dict(id=index, name='Synthetic', status='waiting_provider_limit', reason_detail=reason)
                for index, reason in enumerate(['global_worker_limit', 'active_viewers', 'checking_capacity',
                                                'viewer_preempted', 'provider_usage_unavailable'], 1)
            ],
        )
        current = batch.service.get_status()['queue']
        assert current['wait_reasons'] == ['global_limit', 'provider_capacity', 'viewers']
        assert current['eta_window']['confidence'] == 'low'
        return {'planned_streams_count': 2, 'planned_skipped_count': 0}

    batch.service._check_channel_concurrent = observe
    result = batch.run(ids=[1])
    assert not result[1].get('error'), result
    assert not batch.status[0]['wait_reasons']
    assert batch.status[0]['eta_window'] is None


def test_history_is_comparable_bounded_and_expires(monkeypatch):
    from apps.stream.checker import batch_forecast

    tick = 0
    monkeypatch.setattr(batch_forecast, 'time', SimpleNamespace(monotonic=lambda: tick))
    profile = ('p1', 1, False)
    other = ('p2', 1, False)

    def make(work, history, **options):
        return batch_forecast.BatchForecast(work, {}, history, mode='full', force=False, **options)

    run = make([profile] * 2, {}, overlap=True)
    run.finish(profile, 40)
    run.finish(profile, 60)
    history = run.remember({})

    def estimate(work, overlap=True):
        status = {'eta_seconds': 240, 'wait_reasons': []}
        make(work, history, overlap=overlap).estimate(status)
        return status['eta_seconds']

    assert estimate([profile, profile]) == 100
    assert estimate([other]) == 240
    assert estimate([profile], overlap=False) == 240
    tick = 86401
    assert estimate([profile]) == 240
    keys = [(str(n), 2, False) for n in range(150)]
    run = make(keys, history, overlap=True)
    for key in keys:
        run.finish(key, 30)
    assert len(run.remember(history)) == 128


def test_confidence_uses_each_remaining_group_instead_of_the_global_sample_count():
    from apps.stream.checker.batch_forecast import BatchForecast

    fast, slow = ('standard', 1, False), ('retry', 1, False)
    forecast = BatchForecast([fast] * 10 + [slow] * 10, {}, {}, mode='full', force=True, overlap=False)
    for _ in range(9):
        forecast.finish(fast, 30)

    def confidence(*waiting):
        queue = {'eta_seconds': 1200, 'wait_reasons': waiting}
        forecast.estimate(queue)
        return queue['eta_window']['confidence']

    assert confidence() == 'low'
    for n in range(1, 9):
        forecast.finish(slow, 90)
        assert confidence() == ('low' if n < 3 else 'medium' if n < 8 else 'high')
    assert confidence('viewers') == 'low'
    forecast.finish(slow, 390)
    assert confidence() != 'high'


def test_prior_evidence_alone_cannot_raise_confidence_for_an_unseen_group():
    from apps.stream.checker.batch_forecast import BatchForecast

    fast, slow = ('standard', 1, False), ('retry', 1, False)
    options = dict(mode='full', force=True, overlap=False)
    prior = BatchForecast([slow] * 8, {}, {}, **options)
    for _ in range(8):
        prior.finish(slow, 90)
    current = BatchForecast([fast] * 8 + [slow], {}, prior.remember({}), **options)
    for _ in range(8):
        current.finish(fast, 30)
    queue = {'eta_seconds': 120, 'wait_reasons': []}
    current.estimate(queue)
    assert queue['eta_seconds'] == 90
    assert queue['eta_window']['confidence'] == 'low'


REGULAR = [30, 30, 60, 90] * 4
IRREGULAR = [30, 33, 60, 85, 31, 32, 46, 99, 29, 30, 101, 93, 33, 28, 76, 121]


@pytest.mark.parametrize('durations, overlap, expected, before, after', [
    (REGULAR, False, 840, [810, 540, 270], [0, 0, 0]),
    (REGULAR, True, 720, [900, 600, 300], [0, 0, 0]),
    (IRREGULAR, False, 927, [721, 449, 222], [95, 95, 35]),
    (IRREGULAR, True, 809, [809, 506, 250], [97, 99, 37]),
])
def test_virtual_elapsed_and_error_against_previous_eta(batch, monkeypatch, durations, overlap, expected,
                                                        before, after):
    """Only intervention is virtual time. Preserve full analyzer arguments and writes."""
    from apps.stream.checker import batch as execution, batch_forecast

    names = ['standard', 'standard', 'capacity', 'retry'] * 4
    for cid, name in enumerate(names, 1):
        batch.channels[cid] = dict(id=cid, uuid=f'channel-{cid}', streams=[cid], name=f'Channel {cid}')
        account = 1 if cid % 2 else 2
        batch.streams[cid] = dict(id=cid, name=f'Feed {cid}', m3u_account_id=account,
                                  url=f'https://test.invalid/live/u{account}/test/{cid}', stream_stats={})
        batch.selected[cid] = name
    batch.udi.get_valid_stream_ids.return_value = set(batch.streams)
    batch.service.config.config['stream_analysis'].update(ffmpeg_duration=30, timeout=60, stream_startup_buffer=10)
    elapsed = 0
    completion_times = []
    clock = SimpleNamespace(monotonic=lambda: elapsed)
    monkeypatch.setattr(execution, 'time', clock)
    monkeypatch.setattr(batch_forecast, 'time', clock)
    monkeypatch.setattr(batch.service, '_elapsed_seconds_since', lambda _: elapsed)
    schedule = limits.SmartStreamScheduler.check_streams_with_limits

    def timed(scheduler, **options):
        nonlocal elapsed
        rows = schedule(scheduler, **options)
        elapsed += max(durations[row['stream_id'] - 1] for row in rows)
        completion_times.extend([elapsed] * len(rows))
        return rows

    monkeypatch.setattr(limits.SmartStreamScheduler, 'check_streams_with_limits', timed)
    results = batch.run(ids=range(1, 17), allow_channel_overlap=overlap)
    assert len(results) == len(batch.calls) == len(batch.writes) == len(batch.status) == 16
    assert elapsed == expected
    old_errors, current_errors = [], []
    for n in (4, 8, 12):
        status = batch.status[n - 1]
        old = max(status['eta_stream_seconds'], status['eta_channel_seconds'])
        actual = elapsed - completion_times[n - 1]
        old_errors.append(abs(old - actual))
        current_errors.append(abs(status['eta_seconds'] - actual))
        assert status['eta_window']['min_seconds'] <= actual <= status['eta_window']['max_seconds']
        assert status['eta_window']['confidence'] != 'high'
    assert old_errors == before
    assert current_errors == after
