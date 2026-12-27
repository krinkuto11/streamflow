"""Configuration, live status and durable limits without network or media."""

from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
import pytest

from apps.api.automation_handlers import handle_global_automation_settings_response
from apps.automation.automation_config_manager import AutomationConfigManager
from apps.automation.full_check import FullCheck, MANIFEST
from apps.database.connection import get_session
from apps.database.models import SystemSetting
from apps.stream.checker.batch_forecast import BatchForecast
from apps.stream.checker.overlap_progress import OverlapProgress
from backend.tests.test_full_check_overlap import batch  # noqa: F401
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


def _settings(config, runtime, **updates):
    with Flask(__name__).app_context():
        response, code = handle_global_automation_settings_response(
            method='PUT' if updates else 'GET', updates=updates, get_automation_config_manager=lambda: config,
            check_wizard_complete=lambda: False, get_automation_manager=lambda: runtime,
        )
        return code, response.get_json()


def test_settings_keep_preference_separate_from_opt_in():
    config = AutomationConfigManager()
    runtime = SimpleNamespace(config={})
    assert _settings(config, runtime)[1]['allow_channel_overlap'] is False
    assert _settings(config, runtime)[1]['channel_overlap_limit'] == 2
    for limit in (2, 4, 3):
        code, result = _settings(config, runtime, allow_channel_overlap=True, channel_overlap_limit=limit)
        assert code == 200 and result['settings']['channel_overlap_limit'] == limit
        assert _settings(AutomationConfigManager(), runtime)[1]['allow_channel_overlap'] is True
    code, result = _settings(config, runtime, allow_channel_overlap=False)
    assert code == 200 and result['settings']['allow_channel_overlap'] is False
    assert result['settings']['channel_overlap_limit'] == 3
    assert _settings(config, runtime, channel_overlap_limit=4)[1]['settings']['allow_channel_overlap'] is False
    assert _settings(config, runtime, allow_channel_overlap=True)[1]['settings']['channel_overlap_limit'] == 4


@pytest.mark.parametrize('bad', [None, False, True, 0, 1, 5, 2.0, '3', [], {}])
def test_bad_limit_rejects_entire_settings_request_before_any_writes(bad):
    config = AutomationConfigManager()
    runtime = SimpleNamespace(config={}, update_config=Mock())
    changes = dict(allow_channel_overlap=True, channel_overlap_limit=bad, enabled_m3u_accounts=[1])
    assert _settings(config, runtime, **changes)[0] == 400
    assert config.update_global_settings(settings=changes) is False
    runtime.update_config.assert_not_called()
    assert config.get_global_settings()['allow_channel_overlap'] is False
    assert config.get_global_settings()['channel_overlap_limit'] == 2


def test_old_enabled_configuration_does_not_opt_in_to_a_larger_window():
    config = AutomationConfigManager()
    config.db.set_system_setting('allow_channel_overlap', True)
    assert config.get_global_settings()['channel_overlap_limit'] == 2
    # Reading an old installation needs no migration or implicit write.
    assert config.db.get_system_setting('channel_overlap_limit') is None
    config.db.set_system_setting('channel_overlap_limit', '4')
    assert config.get_global_settings()['channel_overlap_limit'] == 2


@pytest.mark.parametrize('allow,limit,mode,expected', [
    (True, None, 'automation_quality_check', 2),
    (True, 3, 'automation_quality_check', 3),
    (True, 4, 'automation_quality_check', 4),
    (True, 99, 'automation_quality_check', 2),
    (True, 4, 'teamarr_preflight', 1),
    (False, 4, 'automation_quality_check', 1),
])
def test_queue_exposes_effective_ceiling_only_for_the_active_batch(batch, monkeypatch, allow, limit, mode, expected):
    snapshots = []

    def observe(cid, **kwargs):
        snapshots.append(batch.service.get_status()['queue'])
        return dict(success=True, checked_streams=[])

    monkeypatch.setattr(batch.service, '_check_channel_concurrent', observe)
    options = {} if limit is None else {'channel_overlap_limit': limit}
    batch.run(run_mode=mode, allow_channel_overlap=allow, **options)
    assert len(snapshots) == 2
    for queue in snapshots:
        assert queue['channel_overlap_enabled'] is (expected > 1)
        assert queue['channel_overlap_limit'] == expected
        assert queue['active_channel_count'] == 1
    idle = batch.service.get_status()['queue']
    assert idle['channel_overlap_limit'] == 1 and not idle['channel_overlap_enabled']


def test_queue_estimates_count_all_active_channels_once(batch):
    channels = [(cid, f'Channel {cid}', [{'id': cid * 10}]) for cid in range(1, 5)]
    tracker = OverlapProgress(7, channels[0], channels[1], following=channels[2:])
    for sid in (10, 20, 40):
        tracker.start(sid)
    tracker.defer(30, 'active_viewers')
    batch.service.sync_batch_state = dict(
        active=True, generation=7, current_channel=1, total_channels=7, completed=1, failed=0,
        in_progress=4, overlap_progress=tracker, channel_overlap_enabled=True, channel_overlap_limit=4,
        in_progress_streams_count=4, queued_streams_count=3,
    )
    queue = batch.service.get_status()['queue']
    assert queue['active_channel_count'] == len(queue['active_channels']) == 4
    assert queue['queued'] == 2 and queue['queued_streams_count'] == 3
    assert queue['eta_provider_waiting_streams'] == 1
    assert queue['eta_active_stream_workers'] == queue['eta_effective_workers'] == 3
    assert queue['wait_reasons'] == ['viewers']


def test_forecast_does_not_reuse_evidence_from_a_different_effective_window():
    key = ('profile', 5, False, False)

    def history(limit, **kwargs):
        return BatchForecast([key], {}, kwargs.get('history', {}), mode='full', force=False,
                             overlap=kwargs.get('enabled', True), channel_overlap_limit=limit)

    large = history(4)
    large.finish(key, 9)
    saved = large.remember({})
    assert history(4, history=saved).prior[key].seconds == 9
    for limit in (2, 3):
        assert not history(limit, history=saved).prior
    assert history(4, enabled=False).scope == history(2, enabled=False).scope
    assert history(4, enabled=False).scope != history(4).scope


@pytest.mark.parametrize('enabled,expected', [(False, 1), (True, 2)])
def test_resume_old_manifest_keeps_original_ceiling(enabled, expected):
    with get_session() as db, db.begin():
        db.add(SystemSetting(key=MANIFEST, value=dict(
            overlap=enabled, channels=[1, 2, 3], elapsed=10, started_at='2026-01-02T03:04:05',
            forced=False, forced_period_id=None, phase='quality_checking', run_id='automation-100-1',
        )))
    check = FullCheck()
    assert check.status({})['channel_overlap_limit'] == expected
    assert check.claim('automation-100-1')
    assert check.restrict_overlap(4) == expected
    assert check.status({})['channel_overlap_enabled'] is enabled


@pytest.mark.integration
def test_disabled_parallel_checker_keeps_checkpoint_and_batch_sequential(period_run, monkeypatch):
    period_run.add_period('Full', (1, 2), limit=12, due=True)
    assert period_run.config.update_global_settings(settings=dict(allow_channel_overlap=True, channel_overlap_limit=4))
    period_run.checker.config.config['concurrent_streams']['enabled'] = False
    observed = []

    def observe(**kwargs):
        observed.append((kwargs['allow_channel_overlap'], kwargs['channel_overlap_limit'],
                         period_run.manager.get_run_status()['channel_overlap_limit']))
        return {cid: dict(success=True, checked_streams=[]) for cid in kwargs['channel_ids']}

    monkeypatch.setattr(period_run.checker, 'check_channels_synchronously', observe)
    period_run.run()
    assert observed == [(False, 1, 1)]


@pytest.mark.integration
@pytest.mark.parametrize('reduce_to', [1, 3])
def test_two_pauses_and_restarts_never_raise_the_saved_limit(period_run, monkeypatch, reduce_to):
    config, manager = period_run.config, period_run.manager
    pid = period_run.add_period('Full', (1, 2, 3), limit=12, due=True)
    observed = []

    def check_batch(**kwargs):
        limit = kwargs['channel_overlap_limit']
        assert kwargs['allow_channel_overlap'] is (limit > 1)
        status = manager.get_run_status()
        assert status['channel_overlap_limit'] == limit
        cid = kwargs['channel_ids'][0]
        observed.append((cid, limit))
        result = dict(success=True, checked_streams=[])
        kwargs['checkpoint_callback'](cid, result)
        if len(observed) < 3:
            assert manager.maintenance_action('pause', status['run_id'])
        return {cid: result}

    monkeypatch.setattr(period_run.checker, 'check_channels_synchronously', check_batch)
    assert config.update_global_settings(settings=dict(allow_channel_overlap=True, channel_overlap_limit=4))
    manager.run_automation_cycle(forced=True, forced_period_id=pid)
    state = manager.get_run_status()
    assert state['state'] == 'paused' and state['channel_overlap_limit'] == 4
    for new_limit, expected_saved in ((reduce_to, 4), (4, reduce_to)):
        assert config.update_global_settings(settings=dict(
            allow_channel_overlap=new_limit > 1, channel_overlap_limit=max(2, new_limit),
        ))
        manager.full_check = FullCheck()
        assert manager.get_run_status()['channel_overlap_limit'] == expected_saved
        assert manager.full_check.claim(state['run_id'])
        manager._run_claimed_cycle(True, pid, manager.full_check.checkpoint)
    assert observed == [(1, 4), (2, reduce_to), (3, reduce_to)]
    assert manager.get_run_status()['state'] == 'completed'
    assert manager.get_run_status()['channel_overlap_limit'] == 1
    assert FullCheck().load() is None
