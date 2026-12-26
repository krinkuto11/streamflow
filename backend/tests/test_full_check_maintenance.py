"""Independent maintenance state and the real period / checker integration."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
import pytest

from apps.automation import automated_stream_manager as automation
from apps.automation.full_check import FullCheck, MAX_AGE, ResumeBlocked, ROWS, MANIFEST, inventory
from apps.database.connection import get_session
from apps.database.models import SystemSetting
from apps.api.automation_handlers import maintenance_response
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


def scenario():
    channels = {i: {'id': i, 'streams': [i]} for i in range(1, 292)}
    streams = {i: {'id': i, 'name': 'secret label', 'm3u_account': 1,
                   'url': 'https://secret.invalid/account/password/' + str(i)} for i in channels}
    udi = SimpleNamespace(get_channel_by_id=channels.get, get_stream_by_id=streams.get)
    profiles = {'1': {'checking': True, 'api_key': 'secret'}}
    periods = {('12', 'secret'): {'channel_profile_ids': dict.fromkeys(channels, '1'), 'priority': 2}}
    status = dict(run_id='automation-100-1', started_at=datetime.now().isoformat(),
                  forced=False, forced_period_id=None)
    check = FullCheck()
    assert check.claim()
    check.begin(status, periods=periods, profiles=profiles, channels=list(channels),
                targets={}, report={}, overlap=False)
    for cid in range(1, 56):
        check.record(udi, cid, {
            'success': True, 'password': 'secret',
            'checked_streams': [{'id': cid, 'status': 'completed', 'name': 'secret',
                                 'stream_url': 'https://secret.invalid/', 'fps': 50,
                                 'provider_check': {'wait_s': 1, 'error': {'nested': 'secret'}}}]
        }, cid * 10)
    check.record(udi, 56, {'aborted': True}, 999)
    assert not check.request('stale-id')
    assert check.request(status['run_id']) and check.close_admission()
    check.release()
    return udi, periods, profiles, channels, streams


def test_recover_55_of_291_after_recreation_and_revalidate(monkeypatch):
    udi, periods, profiles, channels, streams = scenario()
    with get_session() as db:
        raw = json.dumps([r.value for r in db.query(SystemSetting).filter(SystemSetting.key.startswith(MANIFEST))])
        assert all(word not in raw for word in ('secret', 'password', 'api_key', 'https://', 'stream_url'))
    new = FullCheck()
    state = new.status({})
    assert state['state'] == 'paused' and not state['active'] and not state.get('completed_at')
    assert (state['current'], state['total'], state['elapsed_seconds']) == (55, 291, 550)
    assert not new.claim() and not new.claim('other')
    assert new.claim(state['run_id']) and not new.claim(state['run_id'])
    new.check_scope(periods, profiles)
    assert len(new.restore(udi, channels)) == 55
    channels[3]['streams'] = []
    streams[4]['url'] += '/changed'
    streams[5]['m3u_account'] = 2
    streams.pop(6)
    with get_session() as db, db.begin():
        row = db.get(SystemSetting, ROWS + '7')
        row.value = {**row.value, 'at': row.value['at'] - MAX_AGE - 1}
    prior = new.restore(udi, channels)
    assert set(prior) == set(range(1, 56)) - {3, 4, 5, 6, 7}
    assert prior[1]['checked_streams'][0]['provider_check'] == {'wait_s': 1}
    assert prior[1]['checked_streams'][0]['name'] == 'secret label'
    new.release()
    assert FullCheck().status({})['current'] == 50


def test_resume_normalizes_matching_provider_ids_and_expires_changed_or_conflicting_ones():
    udi, _, _, channels, streams = scenario()
    streams[1].update(m3u_account=None, m3u_account_id='1')
    streams[2].update(m3u_account={'id': '1', 'name': 'renamed'}, m3u_account_id=None)
    streams[3].update(m3u_account={'id': 1}, m3u_account_id='1')
    streams[4].update(m3u_account=None, m3u_account_id=9)
    streams[5].update(m3u_account={'id': 9}, m3u_account_id=None)
    streams[6].update(m3u_account=1, m3u_account_id=9)
    streams[7].update(m3u_account=None, m3u_account_id=None)
    streams[8].pop('m3u_account')
    streams[8]['m3u_account_id'] = 1
    recovered = FullCheck()
    recovered.load()
    streams[56].pop('m3u_account')
    streams[56]['m3u_account_id'] = 17
    recovered.record(udi, 56, {'success': True}, 600)
    assert set(recovered.restore(udi, channels)) == set(range(1, 57)) - {4, 5, 6, 7}
    streams[56]['m3u_account_id'] = 18
    assert 56 not in recovered.restore(udi, channels)


def test_unresolved_provider_does_not_confirm_a_new_checkpoint():
    udi, _, _, _, streams = scenario()
    recovered = FullCheck()
    recovered.load()
    for value in (None, '', {'id': None}, {}, False, 0, -1, 1.5, 'alias'):
        streams[56].update(m3u_account=None, m3u_account_id=value)
        assert inventory(udi, 56) is None
        recovered.record(udi, 56, {'success': True}, 600)
        assert 56 not in recovered.confirmed
    streams[56].update(is_custom=True, m3u_account_id=None)
    recovered.record(udi, 56, {'success': True}, 600)
    assert FullCheck().status({})['current'] == 56
    streams[56].update(is_custom=False, m3u_account_id=1)
    assert 56 not in recovered.restore(udi, list(streams))


def test_profile_or_assignment_changed_and_publication_crash_block_resume():
    udi, periods, profiles, channels, streams = scenario()
    new = FullCheck()
    new.load()
    with pytest.raises(ResumeBlocked):
        new.check_scope(periods, {'1': {'checking': False}})
    periods[('12', 'secret')]['channel_profile_ids'][18] = '2'
    with pytest.raises(ResumeBlocked):
        new.check_scope(periods, profiles)
    new.publishing()
    state = FullCheck().status({})
    assert state['can_discard'] and not state['can_resume'] and state['resume_blocked_reason']
    assert not FullCheck().claim(state['run_id'])


def test_api_binds_control_to_the_observed_run():
    manager = Mock()
    manager.maintenance_action.return_value = False
    with Flask(__name__).app_context():
        def call(payload):
            return maintenance_response(action='resume', payload=payload, get_automation_manager=lambda: manager)[1]
        assert call({}) == call({'run_id': 'a', 'command': 'x'}) == 400
        assert call({'run_id': 'old'}) == 409
        manager.maintenance_action.return_value = True
        assert call({'run_id': 'current'}) == 202
        manager.maintenance_action.assert_called_with('resume', 'current')


def test_quality_stage_resets_matching_progress():
    manager = automation.AutomatedStreamManager()
    manager._start_run_status()
    manager._update_run_progress(stage_key='stream_matching', current=10000, total=10000, message='Done')
    manager._update_run_status(stage='quality_checking', progress={'current': 0, 'total': 222})
    state = manager.get_run_status()
    assert (state['current'], state['total'], state['percent']) == (0, 222, 0)


@pytest.mark.integration
@pytest.mark.parametrize('manual', [True, False])
def test_pause_actual_period_then_resume_without_repeating_work(period_run, monkeypatch, manual):
    manager = period_run.manager
    pid = period_run.add_period('Full', (1, 2, 3), limit=12, due=True)
    check = manager.full_check
    record = check.record

    def stop_after_first(*args, **kwargs):
        record(*args, **kwargs)
        assert manager.maintenance_action('pause', manager.get_run_status()['run_id'])

    monkeypatch.setattr(check, 'record', stop_after_first)
    manager.run_automation_cycle(forced=manual, forced_period_id=pid if manual else None)
    state = manager.get_run_status()
    assert state['state'] == 'paused' and state['current'] == 1
    assert not state['active'] and not period_run.checker.get_status()['automation_cycle_active']
    first_measured = list(period_run.probed)
    assert first_measured
    assert not manager.changelog.add_automation_run_entry.called
    manager.full_check = FullCheck()
    # Ordinary scheduler tick while paused must neither create a run nor advance timers.
    manager.run_automation_cycle()
    assert manager.get_run_status()['run_id'] == state['run_id']
    assert period_run.probed == first_measured
    for name in ('refresh_playlists', 'discover_and_assign_streams', 'validate_and_remove_non_matching_streams'):
        monkeypatch.setattr(manager, name, Mock(side_effect=AssertionError('repeated matching')))
    assert manager.full_check.claim(state['run_id'])
    manager._run_claimed_cycle(manual, pid if manual else None, manager.full_check.checkpoint)
    final = manager.get_run_status()
    assert final['state'] == 'completed' and final['run_id'] == state['run_id']
    assert final['current'] == final['total'] == 3
    assert all(period_run.probed.count(sid) == 1 for sid in first_measured)
    manager.changelog.add_automation_run_entry.assert_called_once()
    assert manager.changelog.add_automation_run_entry.call_args.args[0]['streams_analyzed'] == len(period_run.probed)
    assert FullCheck().load() is None


@pytest.mark.integration
def test_resumed_duration_counts_each_segment_once_and_excludes_pause(period_run, monkeypatch):
    manager = period_run.manager
    pid = period_run.add_period('Full', (1, 2, 3), limit=12, due=True)
    clock = datetime(2026, 1, 1, 12)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock if tz is None else clock.astimezone(tz)

    measure = period_run.checker.check_channels_synchronously
    segments = iter((17, 23))

    def timed_measure(**kwargs):
        nonlocal clock
        clock += timedelta(seconds=next(segments))
        return measure(**kwargs)

    record = manager.full_check.record

    def pause_after_first(*args, **kwargs):
        record(*args, **kwargs)
        manager.full_check.requested.set()

    monkeypatch.setattr(automation, 'datetime', Clock)
    monkeypatch.setattr(period_run.checker, 'check_channels_synchronously', timed_measure)
    monkeypatch.setattr(manager.full_check, 'record', pause_after_first)
    manager.run_automation_cycle(forced=True, forced_period_id=pid)
    paused = manager.get_run_status()
    assert paused['state'] == 'paused' and paused['elapsed_seconds'] == 17

    clock += timedelta(hours=2)
    manager.full_check = FullCheck()
    assert manager.full_check.claim(paused['run_id'])
    manager._run_claimed_cycle(True, pid, manager.full_check.checkpoint)
    assert manager.changelog.add_automation_run_entry.call_args.args[0]['duration'] == '40s'
    assert manager.get_run_status()['durations']['total_cycle_seconds'] == 40


@pytest.mark.integration
def test_changed_assignment_keeps_checkpoint_until_explicit_discard(period_run, monkeypatch):
    manager = period_run.manager
    pid = period_run.add_period('Full', (1, 2), limit=12, due=True)
    original = manager.full_check.record

    def pause(*args, **kwargs):
        original(*args, **kwargs)
        manager.full_check.requested.set()

    monkeypatch.setattr(manager.full_check, 'record', pause)
    manager.run_automation_cycle()
    before = manager.get_run_status()
    run_id = before['run_id']
    assert before['state'] == 'paused' and not manager.maintenance_action('discard', 'wrong')
    assert period_run.config.assign_period_to_channels(pid, [3], period_run.add_profile('Other', 8))
    assert manager.full_check.claim(run_id)
    manager._run_claimed_cycle(False, None, manager.full_check.checkpoint)
    state = manager.get_run_status()
    assert not state['can_resume'] and state['can_discard'] and state['resume_blocked_reason']
    assert not manager.maintenance_action('resume', run_id)
    assert manager.maintenance_action('discard', run_id)
    assert manager.get_run_status()['state'] == 'aborted'
    assert FullCheck().load() is None
    assert pid in manager.period_last_run
    manager.changelog.add_automation_run_entry.assert_not_called()


@pytest.mark.integration
def test_db_failure_after_measurements_does_not_repeat_or_look_successful(period_run):
    manager = period_run.manager
    period_run.add_period('Full', (1, 2), limit=12, due=True)
    manager.changelog.add_automation_run_entry.return_value = False
    with pytest.raises(RuntimeError, match='saved report'):
        manager.run_automation_cycle(forced=True)
    state = manager.get_run_status()
    assert state['state'] == 'paused' and not state['can_resume']
    manager.run_automation_cycle(forced=True)
    manager.changelog.add_automation_run_entry.assert_called_once()
