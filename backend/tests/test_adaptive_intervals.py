"""Only fake schedulers and an isolated SQL database. No media or external I/O."""
from datetime import datetime
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.automation import adaptive_intervals as adaptive
from apps.automation.full_check import project
from apps.database import connection
from apps.database.models import SystemSetting
from apps.stream import stream_checker_service
from apps.telemetry.check_results import iter_group_results, provider_id
from backend.tests.test_full_check_overlap import batch  # noqa: F401
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


POLICY = {'enabled': True, 'stable_hours': 12, 'full_hours': 24}
GOOD = {'resolution': '1920x1080', 'source_fps': 50, 'ffmpeg_output_bitrate': 5000,
        'video_codec': 'h264', 'audio_codec': 'aac'}
HOUR = 3600


@pytest.mark.parametrize('bad', [
    None, True, [], {}, {'enabled': True}, {**POLICY, 'enabled': 1}, {**POLICY, 'extra': 3},
    {**POLICY, 'stable_hours': '12'}, {**POLICY, 'stable_hours': True}, {**POLICY, 'full_hours': 5},
    {**POLICY, 'full_hours': 169}, {**POLICY, 'full_hours': 11}, {**POLICY, 'stable_hours': 2},
    {**POLICY, 'stable_hours': 73, 'full_hours': 96}, {**POLICY, 'full_hours': 24.0},
])
def test_bad_policy_is_rejected_and_never_activates(bad):
    with pytest.raises(ValueError):
        adaptive.validate_adaptive_intervals(bad)
    assert not adaptive.enabled({'check_all_streams': True, 'adaptive_intervals': bad})


def test_valid_bounds_and_missing_switches():
    for stable, full in [(3, 6), (72, 168), (6, 6)]:
        policy = dict(POLICY, stable_hours=stable, full_hours=full)
        assert adaptive.validate_adaptive_intervals(policy) == policy
    assert not adaptive.enabled({'check_all_streams': True})
    assert not adaptive.enabled({'adaptive_intervals': POLICY})
    assert not adaptive.enabled({'adaptive_intervals': dict(POLICY, enabled=False), 'check_all_streams': True})


@pytest.fixture
def clock(monkeypatch):
    stamp = [int(datetime.now().timestamp())]
    monkeypatch.setattr(adaptive, '_now', lambda: stamp[0])
    return stamp


def history():
    with connection.get_session() as db:
        return {row.key: row.value for row in db.query(SystemSetting)
                .filter(SystemSetting.key.startswith('adaptive-intervals:'))}


@pytest.fixture
def scheduled(batch, clock):
    batch.selected.update({1: '8', 2: '8'})
    batch.profile['stream_checking'].update(adaptive_intervals=POLICY, check_all_streams=True)
    for sid, source in batch.streams.items():
        source['stream_stats'] = dict(GOOD, ffmpeg_output_bitrate=4000 if sid % 2 else 7500)

    def run(hours=0, ids=(1,), **kwargs):
        clock[0] += int(hours * HOUR)
        batch.calls.clear()
        batch.groups.clear()
        result = batch.run(ids=ids, **{'adaptive_assignments': {cid: [] for cid in ids}, **kwargs})
        assert all(r.get('success') is not False and not r.get('error') for r in result.values()), result
        for cid, order in batch.writes:
            batch.channels[cid]['streams'] = list(order)
        return sorted(row[0] for row in batch.calls), result

    return run


def warm(scheduled):
    assert scheduled()[0] == [11, 12]
    assert scheduled(1)[0] == [11, 12]


def test_two_clean_samples_reuse_only_the_backup_and_preserve_rank(scheduled, batch, clock):
    warm(scheduled)
    before = history()
    calls, result = scheduled(1)
    assert calls == [12]
    assert batch.writes[-1] == (1, [12, 11])
    data = result[1]
    assert [row['stream_id'] for row in data['checked_streams']] == [12, 11]
    assert data['checked_streams'][1]['from_cache'] and data['checked_streams'][1]['skip_reason'] == 'adaptive_interval'
    assert data['skipped_streams'][0]['skip_reason'] == 'adaptive_interval'
    assert project(data)['skipped_streams'][0]['skip_reason'] == 'adaptive_interval'
    prior = next(iter(before.values()))
    current = next(iter(history().values()))
    assert current['sources']['11'] == prior['sources']['11']
    assert current['full_at'] == prior['full_at'] < clock[0]
    assert 'https' not in json.dumps(current) and 'Feed' not in json.dumps(current)
    assert scheduled(11)[0] == [11, 12]


def test_native_ok_and_disabled_visual_checks_reuse_only_the_shared_backup(batch, scheduled, monkeypatch):
    # One physical stream occupies two different ranks. Native probes use "OK",
    # and inactive detectors explicitly return ran=False and completed=False.
    batch.channels[1]['streams'] = [11]
    batch.channels[2]['streams'] = [22, 11]
    batch.profile['stream_checking'].update(
        min_resolution='0x0', min_fps=10, blank_check_enabled=False, freeze_check_enabled=False,
    )
    fake_probe = stream_checker_service.analyze_stream

    def measure(stream_id, **params):
        row = fake_probe(stream_id, **params)
        row.update(status='OK', ffmpeg_exit_code=0, ffmpeg_error_detected=False,
                   audio_stream_present=True, failed_quality_check=False, measurement_incomplete=False,
                   visual_probe_ran=False, visual_probe_completed=False, visual_probe_incomplete=False,
                   blank_probe_ran=False, blank_detected=False, freeze_probe_ran=False, freeze_detected=False)
        if stream_id == 11:
            row.update(resolution='320x192', fps=25, bitrate_kbps=1046)
        return row

    def save(items, **kwargs):
        # Use the actual batch writer's structured metadata on the next read.
        for item in items:
            batch.streams[item['stream_id']]['stream_stats'].update(item['stream_stats'])
        return len(items), 0

    monkeypatch.setattr(stream_checker_service, 'analyze_stream', measure)
    monkeypatch.setattr(stream_checker_service, 'batch_update_stream_stats', save)
    for _ in range(2):
        calls, result = scheduled(1, ids=(1, 2))
        assert calls == [11, 11, 22]
        assert [provider_id(row) for data in result.values() for row in data['checked_streams']
                if row['stream_id'] == 11] == [1, 1]
    stats = batch.streams[11]['stream_stats']
    assert stats['provider_check_fingerprint'] and isinstance(stats['quality_reason_context'], dict)
    states = history()
    assert set(states) == {'adaptive-intervals:v1:1:8', 'adaptive-intervals:v1:2:8'}
    assert all(state['sources']['11']['good'] == 2 for state in states.values())
    calls, result = scheduled(1, ids=(1, 2))
    assert calls == [11, 22]
    assert result[1]['skipped_streams'] == []
    assert result[2]['skipped_streams'][0]['skip_reason'] == 'adaptive_interval'
    assert provider_id(result[2]['skipped_streams'][0]) == 1
    assignments = [(sid, provider_id(row), tags) for row, sid, tags, _ in
                   iter_group_results(result[2], 'checked_streams')]
    assert len(assignments) == 2
    assert (11, 1, ['unchecked']) in assignments


@pytest.mark.parametrize('kwargs', [
    {'force_check': True}, {'run_mode': 'teamarr_preflight'}, {'run_mode': 'manual'},
    {'adaptive_assignments': {}}, {'target_stream_ids': {1: [11, 12]}},
])
def test_manual_targeted_teamarr_and_unselected_jobs_never_advance_the_adaptive_clock(scheduled, kwargs):
    warm(scheduled)
    state = history()
    assert scheduled(1, **kwargs)[0] == [11, 12]
    assert history() == state


def test_targeting_and_partial_work_cannot_postpone_periodic_checks(batch, scheduled, clock):
    warm(scheduled)
    batch.profile['stream_checking']['adaptive_intervals'] = dict(POLICY, stable_hours=6, full_hours=8)
    full_at = clock[0]
    batch.channels[1]['streams'] = [11, 12]
    assert scheduled(3)[0] == [11]
    assert scheduled(2, target_stream_ids={1: [12]})[0] == [12]
    assert scheduled(1)[0] == [12]
    assert next(iter(history().values()))['full_at'] == full_at
    assert scheduled(1, target_stream_ids={1: [11]})[0] == [11]
    assert scheduled(1)[0] == [11, 12]
    assert next(iter(history().values()))['full_at'] == clock[0]


@pytest.mark.parametrize('reason', ['url', 'account', 'metadata', 'stats', 'dead', 'policy', 'profile'])
def test_new_source_or_bad_evidence_is_never_deferred(reason, scheduled, batch):
    warm(scheduled)
    source = batch.streams[11]
    if reason == 'url':
        source['url'] += '/changed'
    elif reason == 'account':
        source['m3u_account_id'] = 3
    elif reason == 'metadata':
        batch.udi.refresh_channel_metadata.return_value['changed_stream_ids'] = [11]
    elif reason == 'stats':
        source['stream_stats']['blank_detected'] = True
    elif reason == 'dead':
        batch.service.dead_streams_tracker.is_dead.side_effect = lambda url: url == source['url']
    elif reason == 'policy':
        batch.profile['stream_checking']['min_bitrate'] += 100
    else:
        batch.selected[1] = '9'
    assert scheduled(1)[0] == [11, 12]


def test_disabled_and_new_matches_only_keep_existing_full_batch_and_overlap(batch, scheduled):
    batch.profile['stream_checking']['adaptive_intervals'] = dict(POLICY, enabled=False)
    for _ in range(3):
        assert scheduled(1)[0] == [11, 12]
    assert not history()
    batch.profile['stream_checking'].update(adaptive_intervals=POLICY, check_all_streams=False)
    assert scheduled(1)[0] == [11, 12]
    assert not history()
    assert scheduled(1, ids=(1, 2), adaptive_assignments={}, allow_channel_overlap=True)[0] == [11, 12, 21, 22]
    assert len(batch.groups) == 1


def test_rematched_source_with_same_id_requires_two_new_clean_samples(scheduled):
    warm(scheduled)
    assert scheduled(1, adaptive_assignments={1: [11]})[0] == [11, 12]
    assert scheduled(1)[0] == [11, 12]
    assert scheduled(1)[0] == [12]


def test_overlapping_scheduler_never_probes_another_channels_stable_backup(scheduled, batch):
    for _ in range(2):
        assert scheduled(1, ids=(1, 2), allow_channel_overlap=True)[0] == [11, 12, 21, 22]
    assert scheduled(1, ids=(1, 2), allow_channel_overlap=True)[0] == [12, 22]
    assert batch.groups == [[12], [22]]


@pytest.mark.parametrize('lower_priority_retry', [False, True])
def test_real_schedule_profile_persistence_retry_and_manual_bypass(period_run, clock, monkeypatch, lower_priority_retry):
    period = period_run.add_period('Adaptive', [6], limit=12, due=True, priority=5, matching=False)
    profile = period_run.config.get_channel_periods(6)[period]
    checking = period_run.config.get_profile(profile)['stream_checking']
    assert period_run.config.update_profile(profile, {
        'stream_checking': {**checking, 'adaptive_intervals': POLICY},
    })
    assert period_run.config.get_profile(profile)['stream_checking']['adaptive_intervals'] == POLICY
    assigned = list(range(601, 613))
    period_run.channels[6]['streams'] = list(assigned)
    monkeypatch.setattr(stream_checker_service, 'batch_update_stream_stats',
                        lambda items, **kwargs: (len(items), 0))

    def run(manual=False):
        clock[0] += HOUR
        period_run.manager.period_last_run.clear()
        period_run.probed.clear()
        report = period_run.run(manual=manual, selected_period=period if manual else None)
        assert period_run.channels[6]['streams'] == assigned
        return sorted(period_run.probed), report

    for _ in range(2):
        assert run()[0] == assigned
    calls, report = run()
    assert calls == [601]
    stats = report['periods'][0]['channels'][0]['steps'][0]['details']
    assert [s['skip_reason'] for s in stats['skipped_streams']] == ['adaptive_interval'] * 11
    state = history()
    retry = period_run.add_period('Retry', [6], limit=12, due=True, matching=False) if lower_priority_retry else period
    period_run.manager._scheduler_retry_state[retry] = {
        'resume_stage': 'quality_checking', 'next_retry_at': '2000-01-01T00:00:00',
        'pending_channel_ids': [6], 'check_all_stream_ids': [6],
    }
    assert run()[0] == assigned
    assert history() == state
    assert run(manual=True)[0] == assigned
    assert history() == state


def test_grace_cannot_be_extended_by_repeated_independent_checks(batch, scheduled, clock):
    batch.profile['stream_checking']['grace_period'] = True
    tracker = batch.service.update_tracker.updates['channels']
    tracker['1'] = {'checked_stream_ids': [11, 12], 'last_check': datetime.fromtimestamp(clock[0]).isoformat()}
    assert scheduled()[0] == []
    assert scheduled(1)[0] == []
    assert scheduled(1)[0] == [11, 12]
    assert scheduled(1)[0] == []
    assert scheduled(1)[0] == [11, 12]
    assert scheduled(2)[0] == [12]
    assert scheduled(10)[0] == [11, 12]
    before = history()
    assert scheduled(force_check=True)[0] == [11, 12]
    assert history() == before


def test_viewer_protection_and_invalidated_stats_do_not_extend_deadlines(batch, scheduled, monkeypatch):
    warm(scheduled)
    state = next(iter(history().values()))
    with monkeypatch.context() as patch:
        patch.setattr(batch.service, '_get_active_viewer_protected_stream_ids', lambda *args: {11})
        calls, result = scheduled(24)
        assert calls == [12] and 11 in batch.writes[-1][1]
        assert result[1]['skipped_streams'][0]['skip_reason'] == 'active_viewer_protected'
    assert next(iter(history().values()))['full_at'] == state['full_at']
    assert scheduled(1)[0] == [11, 12]
    with monkeypatch.context() as patch:
        patch.setattr(stream_checker_service, 'batch_update_stream_stats', lambda *args, **kwargs: (0, 1))
        assert scheduled(12)[0] == [11, 12]
    assert scheduled(1)[0] == [11, 12]


@pytest.mark.parametrize('bad', [
    {'status': 'failed'}, {'blank_detected': True}, {'freeze_detected': True}, {'loop_detected': True},
    {'silent_audio_detected': True}, {'silent_audio_confirmed': True}, {'measurement_incomplete': True},
    {'provider_limit_skipped': True}, {'preempted': True}, {'status': 'cached'},
    {'bitrate_preserved_from_previous_measurement': True}, {'failed_quality_check': True},
    {'audio_stream_present': False}, {'ffmpeg_exit_code': 1}, {'quality_reason_detail': 'missing_bitrate'},
    {'audio_health': {'reason': 'none', 'warnings': ['left_silent']}}, {'audio_health': {'reason': 'incomplete'}},
    {'status': 'Error'}, {'status': 'Timeout'}, {'status': 'PREEMPTED'},
    {'visual_probe_ran': True, 'visual_probe_completed': False},
])
def test_only_two_consecutive_healthy_measurements_establish_stability(bad, clock):
    plan = SimpleNamespace(params={}, thresholds={}, policy=None, matches=lambda _: True, fingerprint='current')
    streams = [{'id': sid, 'url': 'https://test.invalid/' + str(sid), 'stream_stats': GOOD} for sid in (1, 2)]
    checker = Mock()
    checker.dead_streams_tracker.is_dead.return_value = False
    checker._load_stream_stats_blob.return_value = GOOD
    checker._is_stream_dead.return_value = (False, None)

    def tick(**flags):
        clock[0] += HOUR
        cycle = adaptive.prepare_adaptive(
            checker, channel_id=1, profile_id=2, checking={'check_all_streams': True, 'adaptive_intervals': POLICY},
            streams=streams, plans={1: plan, 2: plan}, assigned=[1, 2], protected=set(),
            grace_ids=set(), grace_started=None, changed=set(),
        )
        result = [dict(GOOD, stream_id=1)]
        if 2 not in cycle.reuse:
            result.append(dict(GOOD, stream_id=2, **flags))
        cycle.complete(result, set(), True)
        return cycle.deferred

    assert not tick()
    assert not tick(**bad)
    assert not tick()
    assert not tick()
    assert tick() == {2}
