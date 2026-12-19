"""Exercise custom fallback preservation through validation, discovery and checking."""
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('preserve', [False, True])
@pytest.mark.parametrize('allow_revive', [False, True])
@pytest.mark.parametrize('sequential', [False, True])
def test_existing_offline_custom_survives_matching_append(monkeypatch, preserve, allow_revive, sequential):
    from apps.automation import automated_stream_manager as asm
    from apps.core import api_utils
    from apps.database.manager import get_db_manager
    from apps.stream.stream_checker_service import StreamCheckerService
    from backend.tests.test_concurrent_limiter_integration import (
        _make_bitrate_runtime_udi, _configure_bitrate_runtime_service,
    )

    rows = [
        {'id': 101, 'name': 'News One', 'url': 'http://provider.invalid/101', 'm3u_account': 1},
        {'id': 102, 'name': 'News Two', 'url': 'http://provider.invalid/102', 'm3u_account': 1},
        {'id': 900, 'name': 'Fallback', 'url': 'http://custom.invalid/offline',
         'm3u_account': None, 'is_custom': True},
    ]
    by_id = {row['id']: row for row in rows}
    assigned = [101, 900]
    channel = {'id': 1, 'name': 'News', 'channel_group_id': None, 'streams': assigned, 'tvg_id': 'news'}
    account = {'id': 1, 'name': 'Provider', 'is_active': True, 'max_streams': 1}
    profile = {'id': 'p', 'name': 'Preservation',
               'stream_matching': {'enabled': True, 'validate_existing_streams': True,
                                   'preserve_custom_streams': preserve},
               'stream_checking': {'enabled': True, 'allow_revive': allow_revive,
                                   'remove_dead_streams': True, 'stream_limit': 1},
               'global_action': {'affected': False}}
    effective = {'profile': profile, 'period_id': 'p1',
                 'periods': [{'id': 'p1', 'name': 'P1', 'profile': profile}]}
    udi = _make_bitrate_runtime_udi(1, rows)
    udi.get_channels.side_effect = lambda: [channel]
    udi.get_channel_by_id.side_effect = lambda cid: dict(channel)
    udi.get_channel_streams.side_effect = lambda cid: [by_id[sid] for sid in assigned]
    udi.get_streams.return_value = rows
    udi.get_m3u_accounts.return_value = [account]
    udi.get_stream_by_id.side_effect = by_id.get
    udi.get_valid_stream_ids.return_value = set(by_id)
    acm = Mock()
    acm.get_effective_configuration.return_value = effective
    acm.get_profile.return_value = profile
    monkeypatch.setattr(asm, 'get_udi_manager', lambda: udi)
    monkeypatch.setattr(asm, 'get_automation_config_manager', lambda: acm)
    monkeypatch.setattr('apps.automation.automation_config_manager.get_automation_config_manager', lambda: acm)
    monkeypatch.setattr(asm, 'get_m3u_accounts', lambda: [account])
    monkeypatch.setattr(asm, 'get_streams', lambda **kw: rows)
    monkeypatch.setattr(asm, 'get_stream_checker_service', lambda: Mock())
    sessions = Mock()
    sessions.get_channels_in_active_sessions.return_value = []
    sessions.get_active_sessions.return_value = []
    sessions.is_channel_in_active_session.return_value = False
    monkeypatch.setattr('apps.stream.stream_session_manager.get_session_manager', lambda: sessions)

    assert get_db_manager().set_system_setting(
        'stream_checker_config', {'dead_stream_handling': {'enabled': True}})
    manager = asm.AutomatedStreamManager()
    manager.config['enabled_features']['changelog_tracking'] = False
    manager._m3u_accounts_cache = [account]
    assert manager._is_dead_stream_removal_enabled()
    manager.regex_matcher.add_channel_pattern(
        channel_id='1', name='News', regex_patterns=[r'^News '], enabled=True)
    manager.dead_streams_tracker.mark_as_dead(rows[-1]['url'], 900, 'Fallback', 1, reason='offline')

    monkeypatch.setattr(api_utils, 'get_udi_manager', lambda: udi)
    monkeypatch.setattr(api_utils, 'get_streams', lambda **kw: rows)
    monkeypatch.setattr(api_utils, 'get_valid_stream_ids', lambda: set(by_id))
    monkeypatch.setattr(api_utils, '_fetch_authoritative_channel_stream_ids', lambda cid: list(assigned))
    monkeypatch.setattr(api_utils, '_get_base_url', lambda: 'http://dispatcharr.invalid')
    payloads = []

    def patch_assignment(url, payload):
        payloads.append(list(payload['streams']))
        assigned[:] = payload['streams']
        return Mock(status_code=200)

    monkeypatch.setattr(api_utils, 'patch_request', patch_assignment)
    validation = manager.validate_and_remove_non_matching_streams(force=False, skip_changelog=True)
    assert not validation.get('error'), validation
    before_matching = list(assigned)
    if preserve:
        assert before_matching == [101, 900]
    result = manager.discover_and_assign_streams(force=True, skip_check_trigger=True, skip_changelog=True)
    assert result.get('success', True), result
    assert 102 in assigned, result
    after_matching = list(assigned)

    # Continue the same automation order through the real checker. A source
    # dropped by discovery is no longer in the channel's fetched stream list.
    checker = StreamCheckerService()
    _configure_bitrate_runtime_service(checker, {'channels': {}})
    checker.dead_streams_tracker = manager.dead_streams_tracker
    monkeypatch.setattr('apps.stream.stream_checker_service.get_udi_manager', lambda: udi)
    monkeypatch.setattr('apps.stream.stream_checker_service.get_automation_config_manager', lambda: acm)
    monkeypatch.setattr('apps.stream.stream_checker_service.get_session_manager', lambda: sessions)
    monkeypatch.setattr('apps.stream.stream_checker_service.fetch_channel_streams',
                        lambda cid: [by_id[sid] for sid in assigned])
    monkeypatch.setattr('apps.stream.stream_checker_service._get_base_url', lambda: 'http://dispatcharr.invalid')
    monkeypatch.setattr('apps.stream.stream_checker_service.batch_update_stream_stats', Mock(return_value=(2, 0)))
    checker._require_quality_check_connectivity = Mock(return_value=None)
    checker._check_channel_limits = Mock(return_value=None)
    checker._get_active_viewer_protected_stream_ids = Mock(return_value=set())
    checker._run_deferred_bitrate_rechecks = Mock()
    checker._is_stream_dead = lambda row, *a, **kw: (False, '')
    checker._calculate_stream_score = lambda row, *a, **kw: {101: .8, 102: .6, 900: .99}[row['stream_id']]
    scheduler = Mock()
    scheduler.check_streams_with_limits.side_effect = lambda streams, **kw: [
        {'stream_id': row['id'], 'stream_name': row['name'], 'stream_url': row['url'],
         'resolution': '1920x1080', 'fps': 50, 'bitrate_kbps': 5000,
         'video_codec': 'h264', 'audio_codec': 'aac'} for row in streams]
    monkeypatch.setattr('apps.stream.concurrent_stream_limiter.get_smart_scheduler', lambda **kw: scheduler)
    check = checker._check_channel_sequential if sequential else checker._check_channel_concurrent
    checked = check(1, forced_profile_id='p', force_check_override=True)
    assert not checked.get('error'), checked
    assert not checked.get('skipped'), checked
    if preserve:
        assert after_matching == [101, 102, 900]
        assert assigned == [101, 900]
    else:
        assert 900 not in assigned
