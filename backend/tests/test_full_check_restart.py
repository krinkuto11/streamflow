"""Startup recovery uses the same durable plan, validation and admission as manual resume."""
from datetime import datetime
from types import SimpleNamespace
import threading
import time
from unittest.mock import Mock

import pytest

from apps.automation import full_check as fc
from apps.automation.automated_stream_manager import AutomatedStreamManager
from apps.database.connection import get_session
from apps.database.models import SystemSetting
from apps.udi import startup
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


RUN = 'automation-123-1'
BASE = 'http://dispatcharr.invalid'


@pytest.fixture(autouse=True)
def source(monkeypatch):
    monkeypatch.setenv('DISPATCHARR_BASE_URL', BASE)


def saved(phase='quality_checking'):
    check = fc.FullCheck()
    assert check.claim()
    status = dict(run_id=RUN, started_at=datetime.now().isoformat(), forced=True, forced_period_id=None)
    check.begin(status, periods={}, profiles={}, channels=[1, 2], targets={}, report={}, overlap=False,
                phase=phase)
    return check


def put(key, value):
    if key == fc.RUNNING and isinstance(value, dict):
        value = dict(value, target=fc.fingerprint(BASE))
    with get_session() as db, db.begin():
        db.merge(SystemSetting(key=key, value=value))


def recover():
    check = fc.FullCheck()
    check.prepare_restart()
    return check


@pytest.mark.parametrize('phase', ['before_actions', 'preparing', 'publishing'])
def test_never_repeat_an_unsafe_stage(phase):
    saved().publishing(phase)
    assert not recover().restart_candidate()


@pytest.mark.parametrize('key, value', [
    (fc.RUNNING, None),  # Old checkpoint without an explicit running marker
    (fc.RUNNING, {'run_id': RUN, 'at': 'invalid'}),
    (fc.RUNNING, {'run_id': RUN, 'at': time.time() + 3600}),
    (fc.RUNNING, {'run_id': RUN, 'at': time.time() - fc.MAX_AGE - 1}),
    (fc.RUNNING, {'run_id': 'other', 'at': time.time()}),
    (fc.STOP_REQUEST, {'run_id': RUN, 'all_active': True}),
    (fc.STOP_REQUEST, {'all_active': True}),
    ('auto_resume_full_check', False),
    ('auto_resume_full_check', 'true'),
])
def test_unknown_stale_stopped_and_disabled_remain_manual(key, value):
    saved()
    put(key, value)
    state = recover().status({})
    assert state['can_resume'] and state['can_discard'] and not state['auto_resume_pending']


def test_late_channel_does_not_reverse_a_saved_pause():
    active = saved()
    assert active.request(RUN)
    udi = SimpleNamespace(get_channel_by_id=lambda _: {'streams': [1]},
                          get_stream_by_id=lambda _: {'id': 1, 'm3u_account': 1, 'url': 'a'})
    active.record(udi, 1, {'success': True}, 15)
    state = recover().status({})
    assert state['current'] == 1 and not state['auto_resume_pending']
    assert state['can_resume'] and not state['can_pause']


@pytest.mark.parametrize('when', ['before', 'waiting', 'claimed'])
def test_changed_dispatcharr_requires_review(monkeypatch, when):
    saved()
    monkeypatch.setenv('DISPATCHARR_BASE_URL', BASE + '/')
    if when != 'before':
        check = recover()
        assert check.restart_candidate() == RUN
    if when == 'claimed':
        assert check.claim(RUN, automatic=True)
    monkeypatch.setenv('DISPATCHARR_BASE_URL', 'http://other.invalid')
    if when == 'claimed':
        with pytest.raises(fc.ResumeBlocked, match='Dispatcharr changed'):
            check.restore(None, [1, 2])
    else:
        if when == 'before':
            check = recover()
        assert not check.claim(RUN, automatic=True)
        assert check.status({})['can_resume']


@pytest.mark.parametrize('action', ['pause', 'resume', 'discard', 'setting', 'stop', 'expire'])
def test_operator_wins_during_refresh(monkeypatch, action):
    saved()
    manager = AutomatedStreamManager()
    manager.full_check = recover()
    state = manager.get_run_status()
    assert state['auto_resume_pending'] and state['can_pause'] and state['can_resume']
    assert state['stage_label'] == 'Waiting for Dispatcharr'
    assert not manager.maintenance_action('pause', 'stale')
    thread = Mock()
    monkeypatch.setattr(fc, 'threading', Mock(wraps=threading, Thread=thread))
    if action == 'setting':
        put('auto_resume_full_check', False)
    elif action == 'stop':
        put(fc.STOP_REQUEST, {'run_id': RUN})
    elif action == 'expire':
        put(fc.RUNNING, {'run_id': RUN, 'at': time.time() - fc.MAX_AGE - 1})
    else:
        assert manager.maintenance_action(action, RUN)
    assert not manager.maintenance_action('resume', RUN, automatic=True)
    assert thread.call_count == int(action == 'resume')
    assert not manager.full_check.restart_candidate()
    assert not recover().restart_candidate()


def startup_fakes(monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 0
    fetcher, udi, gate = Mock(), Mock(), Mock()
    gate.status.return_value = dict(paused=False, retry_after=0)
    monkeypatch.setattr(startup, 'time', clock)
    monkeypatch.setattr(startup, 'gate', gate)
    monkeypatch.setattr(startup, 'get_dispatcharr_config', Mock())
    monkeypatch.setattr(startup, 'get_udi_manager', lambda: udi)
    monkeypatch.setattr(startup, 'UDIFetcher', lambda: fetcher)
    return clock, fetcher, udi, gate


def test_wait_past_normal_startup_without_retrying_blocked_credentials(monkeypatch):
    saved()
    manager = AutomatedStreamManager()
    manager.full_check = recover()
    clock, fetcher, udi, gate = startup_fakes(monkeypatch)
    ready = gate.status.return_value
    gate.status.side_effect = [dict(paused=True, retry_after=0), dict(paused=False, retry_after=60),
                               ready, ready, ready, ready, ready]
    fetcher.test_connection.side_effect = [False, False, True, True, True]
    udi.initialize.side_effect = [False, True, True]
    udi.is_network_ready.side_effect = [False, True]
    thread = Mock()
    monkeypatch.setattr(fc, 'threading', Mock(wraps=threading, Thread=thread))

    def wait(seconds):
        thread.assert_not_called()
        assert manager.get_run_status()['auto_resume_pending']
        clock.monotonic.return_value += 301

    clock.sleep.side_effect = wait
    startup.startup_udi_refresh(manager)
    assert clock.sleep.call_count == 5
    assert fetcher.test_connection.call_count == 5
    fetcher.test_connection.assert_called_with(fresh=True)
    udi.initialize.assert_called_with(force_refresh=True)
    thread.return_value.start.assert_called_once()
    assert not manager.maintenance_action('resume', RUN)
    assert not recover().restart_candidate()


def test_no_interrupted_run_keeps_normal_startup_bounded(monkeypatch):
    manager = AutomatedStreamManager()
    manager.full_check.prepare_restart()
    clock, fetcher, udi, _ = startup_fakes(monkeypatch)
    fetcher.test_connection.return_value = False
    clock.sleep.side_effect = lambda _: setattr(clock.monotonic, 'return_value', 301)
    startup.startup_udi_refresh(manager)
    fetcher.test_connection.assert_called_once()
    udi.initialize.assert_not_called()


def test_checkpoint_read_failure_keeps_inventory_refresh_available(monkeypatch):
    saved()
    manager = AutomatedStreamManager()
    manager.full_check = recover()
    monkeypatch.setattr(manager.full_check, '_restart_allowed', Mock(side_effect=RuntimeError('unavailable')))
    _, _, udi, _ = startup_fakes(monkeypatch)
    startup.startup_udi_refresh(manager)
    udi.initialize.assert_called_once_with(force_refresh=True)
    assert not manager.get_run_status()['auto_resume_pending']
    assert manager.get_run_status()['can_resume']


@pytest.mark.integration
@pytest.mark.parametrize('forced', [False, True])
def test_restart_real_quality_stage_resumes_exactly_once(period_run, monkeypatch, forced):
    manager = period_run.manager
    pid = period_run.add_period('Full', (1, 2, 3), limit=12, due=True)
    if forced:
        period_run.config.update_global_settings(settings={'regular_automation_enabled': False})
    check = manager.full_check
    record = check.record

    def interrupt(*args):
        record(*args)
        # Stop the fixture at the first saved channel, with no user pause or release.
        check.requested.set()

    monkeypatch.setattr(check, 'record', interrupt)
    assert check.claim()
    manager._execute_automation_cycle(forced, pid if forced else None, None)
    measured = list(period_run.probed)
    assert measured and len(check.confirmed) == 1
    run_id = check.checkpoint['run_id']
    manager.full_check = recover()
    assert manager.full_check.restart_candidate() == run_id
    manager.run_automation_cycle()
    assert period_run.probed == measured
    for name in ('refresh_playlists', 'discover_and_assign_streams', 'validate_and_remove_non_matching_streams'):
        monkeypatch.setattr(manager, name, Mock(side_effect=AssertionError('repeated matching')))
    startup_fakes(monkeypatch)
    thread = Mock()
    with monkeypatch.context() as handoff:
        handoff.setattr(fc, 'threading', SimpleNamespace(Thread=thread))
        startup.startup_udi_refresh(manager)
        startup.startup_udi_refresh(manager)
        thread.return_value.start.assert_called_once()
    job = thread.call_args.kwargs
    job['target'](*job['args'])
    final = manager.get_run_status()
    assert final['state'] == 'completed' and final['run_id'] == run_id and final['resumed']
    assert final['current'] == final['total'] == 3
    assert all(period_run.probed.count(sid) == 1 for sid in measured)
    manager.changelog.add_automation_run_entry.assert_called_once()
    assert fc.FullCheck().load() is None
