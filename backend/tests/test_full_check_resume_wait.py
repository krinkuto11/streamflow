"""A manual resume owns its checkpoint even with the scheduler switched off."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.automation import automated_stream_manager as automation, full_check
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.fixture
def paused_run(period_run, monkeypatch):
    manager = period_run.manager
    pid = period_run.add_period('Full', (1, 2), limit=12, due=True)
    period_run.config.update_global_settings(settings={'regular_automation_enabled': False})
    record = manager.full_check.record

    def pause_after_one(*args, **kwargs):
        record(*args, **kwargs)
        assert manager.maintenance_action('pause', manager.get_run_status()['run_id'])

    monkeypatch.setattr(manager.full_check, 'record', pause_after_one)
    manager.run_automation_cycle(forced=True, forced_period_id=pid)
    paused = manager.get_run_status()
    assert paused['state'] == 'paused' and paused['current'] == 1
    assert period_run.probed and not manager.automation_running
    monkeypatch.setattr(manager.full_check, 'record', record)
    monkeypatch.setattr(manager, 'start_automation', Mock())
    monkeypatch.setattr(manager, '_preserve_forced_run_intent', Mock())
    return period_run


@pytest.mark.parametrize('outcome, attempts_expected, pause_reason', [
    ('released', 1, None),
    ('reservation_race', 2, None),
    ('timeout', 0, 'still busy'),
    ('reservation_error', 1, 'reservation unavailable'),
    ('scheduler_stop', 0, 'service stopped'),
    ('manual_stop', 0, None),
])
def test_async_resume_waits_for_checker_without_requeueing(
        paused_run, monkeypatch, outcome, attempts_expected, pause_reason):
    manager, checker = paused_run.manager, paused_run.checker
    manager.automation_running = outcome == 'scheduler_stop'
    measured = list(paused_run.probed)
    run_id = manager.get_run_status()['run_id']
    # Capture the asynchronous handoff, then run its real target deterministically.
    thread = Mock()
    with monkeypatch.context() as handoff:
        handoff.setattr(full_check, 'threading', SimpleNamespace(Thread=thread))
        assert manager.maintenance_action('resume', run_id)
        assert not manager.maintenance_action('resume', run_id)
    thread.assert_called_once()
    thread.return_value.start.assert_called_once_with()
    job = thread.call_args.kwargs
    elapsed = 0.0
    waiting = []
    stop_requests = []

    def tick(seconds):
        nonlocal elapsed
        waiting.append(manager.get_run_status())
        elapsed += seconds
        if seconds <= 0 or elapsed > 1:
            pytest.fail('Resume did not respect its checker wait deadline')
        if outcome == 'manual_stop':
            stop_requests.append(manager.request_active_run_stop())
        if outcome == 'scheduler_stop':
            manager.stop_automation()

    monkeypatch.setattr(automation, 'RESUME_CHECKER_WAIT_SECONDS', 1)
    clock = Mock(wraps=automation.time)
    clock.monotonic.side_effect = lambda: 1000 + elapsed
    clock.sleep.side_effect = tick
    monkeypatch.setattr(automation, 'time', clock)
    monkeypatch.setattr(checker, 'get_status',
                        lambda: {'stream_checking_mode': outcome == 'timeout' or elapsed < 0.5})
    reserve = checker.begin_automation_cycle_operation

    def try_reserve():
        if outcome == 'reservation_error':
            raise RuntimeError('checker unavailable')
        return (outcome != 'reservation_race' or elapsed > 0.5) and reserve()

    attempts = Mock(side_effect=try_reserve)
    release = Mock(wraps=checker.end_automation_cycle_operation)
    monkeypatch.setattr(checker, 'begin_automation_cycle_operation', attempts)
    monkeypatch.setattr(checker, 'end_automation_cycle_operation', release)

    job['target'](*job['args'])
    final = manager.get_run_status()
    assert waiting and all(s['run_id'] == run_id and s['state'] == 'queued'
                           and s['resumed'] and not s['can_resume'] for s in waiting)
    assert final['run_id'] == run_id and not manager.automation_running
    assert not manager.force_next_run and not manager.full_check.owner
    manager.start_automation.assert_not_called()
    manager._preserve_forced_run_intent.assert_not_called()
    assert attempts.call_count == attempts_expected
    if pause_reason or outcome == 'manual_stop':
        release.assert_not_called()
        manager.changelog.add_automation_run_entry.assert_not_called()
        assert paused_run.probed == measured
        if outcome == 'manual_stop':
            assert stop_requests == [True]
            assert final['state'] == 'aborted' and full_check.FullCheck().load() is None
        else:
            if outcome == 'timeout':
                assert elapsed == 1
            assert final['state'] == 'paused' and final['can_resume']
            assert pause_reason in final['message'] and final['current'] == 1
            assert full_check.FullCheck().load()['run_id'] == run_id
    else:
        release.assert_called_once_with()
        assert final['state'] == 'completed' and final['current'] == final['total'] == 2
        assert len(paused_run.probed) > len(measured)
        assert all(paused_run.probed.count(sid) == 1 for sid in measured)
        manager.changelog.add_automation_run_entry.assert_called_once()
        assert full_check.FullCheck().load() is None
