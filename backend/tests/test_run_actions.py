"""Profile sequencing, restart receipts, lifecycle and privacy."""
import json
from unittest.mock import Mock

import pytest

from apps.automation.run_actions import runner, transport
from apps.automation.run_actions.catalog import public_catalog, read_catalog
from apps.automation.run_actions.plan import combine, InvalidAction, validate_actions
from apps.automation.run_actions.journal import summary, read_history
from apps.automation.run_actions.runner import Actions
from apps.api.schemas import AutomationProfileCreateSchema, ValidationError
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


def step(sid, kind='webhook', **fields):
    data = dict(id=sid, kind=kind, timeout=30)
    if kind in ('webhook', 'restart', 'wait_healthy', 'check_connection'):
        data['target'] = 'sample'
    return {**data, **fields}


def profile(*steps, after=None):
    return {'run_actions': {'before': list(steps), 'after': after or []}}


@pytest.fixture
def configured(tmp_path, monkeypatch):
    cfg = dict(mode='live', external_restarts_disabled=True, docker=['sample'],
               helper=dict(url='http://helper.invalid', token='x' * 40),
               webhooks={'sample': dict(url='http://receiver.invalid/private', token='private')},
               connections={'sample': dict(url='https://check.invalid')})
    path = tmp_path / 'run-actions.json'
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv('CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(transport, 'idle_for_restart', Mock(return_value=True))
    monkeypatch.setattr(transport, 'request', Mock(return_value=('succeeded', 'OK')))
    monkeypatch.setattr(transport, 'helper_status', Mock(return_value=('succeeded', '')))
    monkeypatch.setattr(transport, 'check_api', Mock(return_value=True))
    owner = Mock()
    owner._is_manual_stop_requested.return_value = False
    owner._manual_stop_requested.wait.return_value = False
    owner._current_run_id.return_value = 'automation-10-1'
    return owner, path, cfg


@pytest.mark.parametrize('bad', [
    {'before': None}, {'before': [dict(step('bad'), url='https://example.invalid')]},
    {'before': [step('a'), step('a')]}, {'after': [step('x', 'exec')]},
    {'before': [step('x', timeout=True)]}, {'before': [step('a', 'delay', seconds=99)]},
    {'before': [step('a', 'restart', target='../docker')]},
    {'before': [step('x', enabled='false')]}, {'before': [step('folder/name')]},
    {'before': [step('x', when='never')]}, {'other': []},
])
def test_bad_request_rejected(bad):
    with pytest.raises(InvalidAction):
        validate_actions(bad)
    with pytest.raises(ValidationError):
        AutomationProfileCreateSchema.from_payload(dict(name='Example', run_actions=bad))


def test_order_priority_shared_actions_and_independent_hooks():
    a, b = step('a', 'restart'), step('b', 'restart')
    p = {
        '1': profile(step('first'), a, step('last'), after=[a]),
        '2': profile(step('first'), b, step('extra', when='scheduled'), step('last')),
        '3': {},
    }
    combined = combine(p, False)
    assert [s['id'] for s in combined['before']] == ['first', 'a', 'extra', 'last']
    assert combined['before'][1]['profiles'] == ['1', '2']
    assert [s['id'] for s in combined['after']] == ['a']
    assert [s['id'] for s in combine(p, True)['before']] == ['first', 'a', 'last']
    with pytest.raises(InvalidAction):
        combine({**p, '4': profile(step('last'), step('first'))}, True)
    with pytest.raises(InvalidAction):
        combine({**p, '4': profile(dict(b, timeout=50))}, True)
    with pytest.raises(InvalidAction):
        combine({**p, '4': profile(step('first', required=False))}, True)


def test_lost_receipt_then_reconcile_no_resend(configured):
    owner, _, _ = configured
    profiles = {'1': profile(step('restart', 'restart'), step('h', 'wait_healthy'), step('hook'))}
    transport.helper_status.side_effect = [('unknown', ''), ('succeeded', ''), ('healthy', ''), ('healthy', '')]
    for _ in range(2):
        Actions(owner, None, profiles, True).run('before')
    assert [c.args[2] for c in transport.helper_status.call_args_list] == ['restart', 'receipt', 'health', 'health']
    assert transport.request.call_count == 1
    assert {s['state'] for s in summary()} == {'succeeded'}
    exported = json.dumps([read_history(), public_catalog(read_catalog())])
    assert not any(word in exported for word in ('private', 'http', 'token', 'xxxxx'))


def test_unknown_webhook_delivery_never_retried(configured):
    owner, _, _ = configured
    transport.request.return_value = ('unknown', 'No confirmation.')
    for _ in range(2):
        with pytest.raises(InvalidAction):
            Actions(owner, None, {'1': profile(step('hook'))}, True).run('before')
    assert transport.request.call_count == 1
    assert summary()[0]['state'] == 'unknown'


def test_interrupted_helper_only_queries_receipt(configured):
    owner, _, _ = configured
    profiles = {'1': profile(step('a', 'restart'))}
    first = Actions(owner, None, profiles, True)
    first.log.mark('before', first.plan['before'][0], 'pending')
    second = Actions(owner, None, profiles, True)
    assert second.run('before') == 'succeeded'
    assert [c.args[2] for c in transport.helper_status.call_args_list] == ['receipt']


@pytest.mark.parametrize('kind', ['webhook', 'restart'])
def test_unknown_or_busy_playback_suppresses_side_effects(configured, kind):
    owner, _, _ = configured
    owner._manual_stop_requested.wait.return_value = True
    transport.idle_for_restart.return_value = False
    with pytest.raises(InvalidAction):
        Actions(owner, None, {'1': profile(step('a', kind))}, True).run('before')
    assert summary()[0]['state'] == 'deferred'
    transport.request.assert_not_called()
    transport.helper_status.assert_not_called()
    transport.idle_for_restart.return_value = True
    assert Actions(owner, None, {'1': profile(step('a', kind))}, True).run('before') == 'succeeded'
    assert transport.request.call_count + transport.helper_status.call_count == 1


@pytest.mark.parametrize('change', ['playback', 'catalog'])
def test_recheck_after_journaling(configured, change):
    owner, path, cfg = configured
    def authorize():
        if change == 'catalog':
            path.write_text(json.dumps(dict(cfg, mode='simulation')))
            return True
        return False
    transport.idle_for_restart.side_effect = lambda _: transport.idle_for_restart.call_count == 1 or authorize()
    actions = Actions(owner, None, {'1': profile(after=[step('done', 'restart')])}, False)
    with pytest.raises(InvalidAction):
        actions.run('after')
    assert summary()[0]['state'] == 'skipped'
    transport.helper_status.assert_not_called()


def test_effective_profile_selection_and_independent_runs(configured):
    owner, _, _ = configured
    profiles = {'1': profile(step('first'), after=[step('last')]),
                '2': profile(step('notify', when='scheduled')), '3': {}}
    for i, ids in enumerate([['1'], ['2'], ['3'], ['1', '2', '3']]):
        owner._current_run_id.return_value = f'automation-12-{i}'
        selected = runner.participating(profiles, ids, ids)
        actions = Actions(owner, None, selected, False)
        actions.run('before')
        actions.run('after')
    assert [c.kwargs['body']['action_id'] for c in transport.request.call_args_list] == [
        'first', 'last', 'notify', 'first', 'notify', 'last']
    assert [r['profiles'] for r in summary()[:3]] == [['1'], ['2'], ['1']]


def test_legacy_rejects_embedded_endpoints_before_storage():
    from flask import Flask
    from apps.api import legacy_automation_handlers as legacy
    get_manager = Mock()
    data = profile(step('id', url='http://untrusted.invalid'))
    with Flask(__name__).app_context():
        for handler, fields in [(legacy.create_automation_profile_legacy_response, {}),
                                (legacy.update_automation_profile_legacy_response, {'profile_id': '1'})]:
            _, status = handler(payload=data, get_automation_config_manager=get_manager, **fields)
            assert status == 400
    get_manager.assert_not_called()


def test_simulation_and_owner_confirmation(configured):
    owner, path, cfg = configured
    cfg.pop('external_restarts_disabled')
    path.write_text(json.dumps(cfg))
    with pytest.raises(InvalidAction):
        Actions(owner, None, {'1': profile(step('x'))}, True)
    cfg.pop('mode')
    path.write_text(json.dumps(cfg))
    actions = Actions(owner, None, {'1': profile(step('x'))}, True)
    assert actions.run('before') == 'succeeded'
    assert summary()[0]['state'] == 'simulated'
    transport.request.assert_not_called()


def test_optional_failure_and_recheck_authorization(configured):
    owner, path, cfg = configured
    transport.request.side_effect = [('failed', 'HTTP 503'), ('succeeded', '')]
    actions = Actions(owner, None, {'1': profile(step('x', required=False), step('y'), after=[step('z')])}, True)
    assert actions.run('before') == 'warning'
    path.write_text(json.dumps(dict(cfg, mode='disabled')))
    with pytest.raises(InvalidAction):
        actions.run('after')
    assert transport.request.call_count == 2


def attach(period_run, before, after):
    pid = period_run.add_period('One', (1, 2), limit=12, due=True)
    profile_id = period_run.config.get_channel_periods(1)[pid]
    assert period_run.config.update_profile(profile_id, profile(*before, after=after))
    return profile_id


@pytest.mark.integration
def test_cycle_order_pause_resume_and_renamed_profile(period_run, configured, monkeypatch):
    manager = period_run.manager
    pid = attach(period_run, [step('first'), step('ready', 'check_api')], [step('last')])
    seen = []
    def receive(target, limit, *, body):
        seen.append((body['action_id'], len(period_run.probed), manager.changelog.add_automation_run_entry.call_count))
        return 'succeeded', ''
    transport.request.side_effect = receive
    check = manager.full_check
    record = check.record

    def pause(*args, **kwargs):
        record(*args, **kwargs)
        check.requested.set()

    monkeypatch.setattr(check, 'record', pause)
    manager.run_automation_cycle()
    state = manager.get_run_status()
    assert state['state'] == 'paused' and seen == [('first', 0, 0)]
    manager.run_automation_cycle()
    assert len(seen) == 1
    assert period_run.config.update_profile(pid, {'name': 'Renamed'})
    monkeypatch.setattr(check, 'record', record)
    assert check.claim(state['run_id'])
    manager._run_claimed_cycle(False, None, check.checkpoint)
    assert manager.get_run_status()['state'] == 'completed'
    assert seen == [('first', 0, 0), ('last', len(period_run.probed), 1)]
    assert transport.check_api.call_count == 2


@pytest.mark.integration
def test_blocked_required_step_no_playlist_measurements_or_post(period_run, configured):
    manager = period_run.manager
    attach(period_run, [step('first')], [step('last')])
    manager.refresh_playlists = Mock()
    transport.request.return_value = ('unknown', 'Timeout')
    manager.run_automation_cycle()
    manager.run_automation_cycle()
    assert manager.get_run_status()['state'] == 'paused'
    assert not period_run.probed and not period_run.writes
    manager.refresh_playlists.assert_not_called()
    manager.changelog.add_automation_run_entry.assert_not_called()
    assert transport.request.call_count == 1


@pytest.mark.integration
def test_post_failure_distinct_from_quality_outcome(period_run, configured):
    manager = period_run.manager
    attach(period_run, [], [step('finish')])
    transport.request.return_value = ('failed', 'HTTP 500')
    manager.run_automation_cycle()
    state = manager.get_run_status()
    assert state['state'] == 'completed' and state['counts']['after_actions'] == 'failed'
    assert summary()[0]['state'] == 'failed'
    manager.changelog.add_automation_run_entry.assert_called_once()
