"""Confirm publication and keep retry-only work from replaying run actions."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from apps.automation import run_report
from apps.automation.automated_stream_manager import ChangelogManager
from apps.automation.full_check import FullCheck
from apps.automation.run_actions import transport
from apps.automation.run_actions.journal import summary
from apps.database import connection
from apps.database.models import Run, SystemSetting
from apps.telemetry import telemetry_db
from backend.tests.test_run_actions import attach, configured, profile, step  # noqa: F401
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401

pytestmark = pytest.mark.integration
RECEIPT = 'automation-action-result:v1'


@pytest.fixture
def cycle(period_run, configured, monkeypatch):
    """Use real SQL writes with the existing isolated scheduler and transport fakes."""
    monkeypatch.setattr(telemetry_db, 'get_session', connection.get_session)
    manager = period_run.manager
    del manager._save_state
    manager.changelog = ChangelogManager()
    attach(period_run, [], [step('last')])
    return manager


def assert_publication_blocked(manager):
    state = manager.get_run_status()
    assert state['state'] == 'paused' and not state['can_resume'] and state['can_discard']
    manager.run_automation_cycle()
    recovered = FullCheck()
    plan = recovered.load()
    assert plan['run_id'] == state['run_id'] and plan['phase'] == 'publishing'
    assert recovered.blocked and not recovered.claim() and not recovered.claim(state['run_id'])
    transport.request.assert_not_called()


@pytest.mark.parametrize('tracking', [True, False])
def test_after_observes_committed_result_and_schedule(cycle, tracking):
    cycle.config['enabled_features']['changelog_tracking'] = tracking
    observed = []

    def after(target, limit, *, body):
        with connection.get_session() as db:
            state = db.get(SystemSetting, 'automation_state').value
            receipt = db.get(SystemSetting, RECEIPT)
            observed.append((state['period_last_run'], db.query(Run).count(), receipt and receipt.value))
        return 'succeeded', ''

    transport.request.side_effect = after
    cycle.run_automation_cycle()
    assert len(observed) == 1
    timestamps, run_count, receipt = observed[0]
    state = cycle.get_run_status()
    assert timestamps and state['state'] == 'completed' and state['counts']['after_actions'] == 'succeeded'
    if tracking:
        assert run_count == 1 and receipt is None
    else:
        assert run_count == 0 and not cycle.changelog.changelog
        assert receipt == {
            'run_id': state['run_id'],
            'outcome': 'completed',
            'channels_reported': 2,
            'streams_analyzed': state['counts']['streams_analyzed'],
        }


@pytest.mark.parametrize('tracking', [True, False])
def test_schedule_commit_failure_cannot_dispatch_or_replay(cycle, tracking, clean_test_db, period_run):
    cycle.config['enabled_features']['changelog_tracking'] = tracking

    def reject_commit(session, flush_context):
        if session.bind is clean_test_db and any(
            isinstance(row, SystemSetting) and row.key == 'automation_state'
            for row in [*session.new, *session.dirty]
        ):
            raise RuntimeError('Simulated storage failure')

    event.listen(Session, 'after_flush', reject_commit)
    try:
        with pytest.raises(RuntimeError, match='saved run state'):
            cycle.run_automation_cycle()
    finally:
        event.remove(Session, 'after_flush', reject_commit)

    measured = list(period_run.probed)
    assert_publication_blocked(cycle)
    assert measured and period_run.probed == measured
    with connection.get_session() as db:
        assert db.get(SystemSetting, RECEIPT) is None
        assert db.get(SystemSetting, 'automation_state') is None
        assert db.query(Run).count() == int(tracking)


@pytest.mark.parametrize('lost_ack', ['report', 'schedule'])
def test_lost_commit_acknowledgement_is_not_success(cycle, monkeypatch, lost_ack):
    owner, method, message = (
        (cycle.changelog, 'add_automation_run_entry', 'saved report')
        if lost_ack == 'report'
        else (cycle, '_save_state', 'saved run state')
    )
    save = getattr(owner, method)

    def lose_acknowledgement(*args, **kwargs):
        assert save(*args, **kwargs)
        return None

    monkeypatch.setattr(owner, method, lose_acknowledgement)
    with pytest.raises(RuntimeError, match=message):
        cycle.run_automation_cycle()
    assert_publication_blocked(cycle)
    with connection.get_session() as db:
        assert db.query(Run).count() == 1
        assert (db.get(SystemSetting, 'automation_state') is not None) == (lost_ack == 'schedule')


@pytest.mark.parametrize('tracking', [True, False])
def test_no_reportable_work_advances_schedule_without_after(cycle, tracking, monkeypatch):
    cycle.config['enabled_features']['changelog_tracking'] = tracking
    monkeypatch.setattr(run_report, '_step_has_impact', lambda step: False)
    cycle.run_automation_cycle()
    state = cycle.get_run_status()
    assert state['state'] == 'completed' and state['counts']['after_actions'] == 'skipped'
    transport.request.assert_not_called()
    assert summary()[0]['state'] == 'skipped'
    assert FullCheck().load() is None
    with connection.get_session() as db:
        assert db.get(SystemSetting, 'automation_state').value['period_last_run']
        assert db.get(SystemSetting, RECEIPT) is None
        assert db.query(Run).count() == 0


def schedule_retry(period_run, stage):
    profile_id = attach(period_run, [step('old-before')], [step('old-after')])
    period = next(iter(period_run.config.get_channel_periods(1)))
    manager = period_run.manager
    result = manager._schedule_connectivity_retries(
        {(period, 'One'): {'channels': [period_run.channels[1], period_run.channels[2]]}},
        message='Interrupted check', selected_channel_ids=[1, 2], completed_channel_ids=[2],
        resume_stage=stage,
    )
    assert result['scheduled']
    manager._scheduler_retry_state[period]['next_retry_at'] = (datetime.now() - timedelta(seconds=1)).isoformat()
    return profile_id


def add_fresh_period(period_run):
    period = period_run.add_period('Fresh', [6], limit=12, due=True)
    profile_id = period_run.config.get_channel_periods(6)[period]
    actions = profile(step('fresh-before'), after=[step('fresh-after')])
    assert period_run.config.update_profile(profile_id, actions)
    return profile_id


def sent_steps():
    return [call.kwargs['body']['action_id'] for call in transport.request.call_args_list]


@pytest.mark.parametrize('stage', ['stream_matching', 'quality_checking'])
def test_retry_period_never_contributes_to_fresh_action_plan(period_run, configured, stage):
    schedule_retry(period_run, stage)
    fresh = add_fresh_period(period_run)
    period_run.run()
    assert {sid // 100 for sid in period_run.probed} == {1, 6}
    assert sent_steps() == ['fresh-before', 'fresh-after']
    assert [row['profiles'] for row in summary()] == [[fresh], [fresh]]
    assert not period_run.manager._scheduler_retry_state


def test_shared_profile_may_win_fresh_work_even_when_it_also_retries(period_run, configured):
    shared = schedule_retry(period_run, 'stream_matching')
    fresh = period_run.add_period('Fresh', [6], limit=12, due=True)
    assert period_run.config.assign_period_to_channels(fresh, [6], shared)
    period_run.run()
    assert sent_steps() == ['old-before', 'old-after']


def test_fresh_matching_alone_cannot_turn_a_quality_retry_into_a_new_full_check(period_run, configured):
    schedule_retry(period_run, 'quality_checking')
    fresh = period_run.add_period('Match only', [6], limit=12, due=True, checking=False)
    profile_id = period_run.config.get_channel_periods(6)[fresh]
    assert period_run.config.update_profile(profile_id, profile(step('fresh'), after=[step('last')]))
    period_run.run()
    assert {sid // 100 for sid in period_run.probed} == {1}
    assert 6 in {cid for cid, _ in period_run.writes}
    transport.request.assert_not_called()
    assert not summary()


def test_deferred_mixed_run_keeps_retry_excluded_before_first_probe(period_run, configured, monkeypatch):
    schedule_retry(period_run, 'stream_matching')
    add_fresh_period(period_run)
    manager = period_run.manager
    transport.idle_for_restart.return_value = False
    with monkeypatch.context() as patch:
        patch.setattr(manager._manual_stop_requested, 'wait', lambda timeout: True)
        manager.run_automation_cycle()
    state = manager.get_run_status()
    assert state['state'] == 'paused' and not period_run.probed
    transport.request.assert_not_called()
    transport.idle_for_restart.return_value = True
    manager.full_check = FullCheck()
    assert manager.full_check.claim(state['run_id'])
    manager._run_claimed_cycle(False, None, manager.full_check.checkpoint)
    assert manager.get_run_status()['state'] == 'completed'
    assert sent_steps() == ['fresh-before', 'fresh-after']
    assert {sid // 100 for sid in period_run.probed} == {1, 6}


@pytest.mark.parametrize('lost_retry', [False, True])
def test_paused_mixed_run_never_promotes_a_retry_to_fresh_work(period_run, configured, monkeypatch, lost_retry):
    schedule_retry(period_run, 'quality_checking')
    add_fresh_period(period_run)
    manager = period_run.manager
    check = manager.full_check
    record = check.record

    def pause(*args, **kwargs):
        record(*args, **kwargs)
        check.requested.set()

    monkeypatch.setattr(check, 'record', pause)
    manager.run_automation_cycle()
    state = manager.get_run_status()
    assert state['state'] == 'paused' and sent_steps() == ['fresh-before']
    manager.full_check = FullCheck()
    if lost_retry:
        manager._scheduler_retry_state.clear()
    assert manager.full_check.claim(state['run_id'])
    manager._run_claimed_cycle(False, None, manager.full_check.checkpoint)
    final = manager.get_run_status()
    if lost_retry:
        assert final['state'] == 'paused' and not final['can_resume']
        assert 'retry state' in final['resume_blocked_reason']
        assert sent_steps() == ['fresh-before']
    else:
        assert final['state'] == 'completed'
        assert sent_steps() == ['fresh-before', 'fresh-after']
        assert {sid // 100 for sid in period_run.probed} == {1, 6}
