"""Shared channel identities and compact, safe dashboard responses."""

from unittest.mock import Mock, patch

import pytest
from flask import Flask

from apps.api.viewer_activity_handlers import _ref, get_viewer_activity_status_response
from apps.stream.playback_stability_service import PlaybackStabilityService
from apps.stream.shadow_blank_monitor_service import ShadowBlankMonitorService
from apps.udi.manager import UDIManager


def manager():
    udi = UDIManager()
    udi._initialized = udi._network_ready = True
    udi._channels_cache = [{'id': 42, 'uuid': 'original', 'name': 'Original'}]
    udi._build_indexes()
    return udi


def test_monitoring_indexes_are_replaced_on_metadata_publish_update_fetch_and_rebuild():
    udi = manager()
    original = udi.get_monitoring_channels()
    assert udi.get_monitoring_channels() is original
    with udi._lock:
        udi._publish_channel({'id': 42, 'uuid': 'published', 'name': 'Published'})
    assert original[0]['original']['name'] == 'Original'
    with pytest.raises(TypeError):
        original[1][42]['name'] = 'overwrite'
    current, _ = udi.get_monitoring_channels()
    assert list(current) == ['published']
    udi.update_channel(42, {'id': 42, 'uuid': 'updated', 'name': 'Updated'})
    assert list(udi.get_monitoring_channels()[0]) == ['updated']
    udi._fetch_channel_read = Mock(return_value={'id': 50, 'uuid': 'fetched'})
    assert udi.get_channel_by_id(50)['uuid'] == 'fetched'
    assert udi.get_monitoring_channels()[0]['fetched']['id'] == 50
    udi._channels_cache = [{'id': 7, 'uuid': 'first'}, {'id': 7, 'uuid': 'last'}]
    udi._build_indexes()
    by_uuid, by_id = udi.get_monitoring_channels()
    assert list(by_uuid) == ['last']
    assert list(by_id) == [7]
    assert by_uuid['last'] is by_id[7]


def test_dashboard_and_playback_share_one_index_without_full_shadow_diagnostics(tmp_path):
    udi = manager()
    clients = [{'user_agent': 'VLC', 'client_id': 'secret-client'}, {'user_agent': 'secret-marker'}]
    raw = {'clients': clients, 'stream_id': 3, 'started_at': 10, 'total_bytes': 123}
    udi.get_proxy_status = Mock(return_value={'42': raw})
    udi._shadow_watcher_user_agent = Mock(return_value='secret-marker')
    udi.get_stream_by_id = Mock(return_value={'url': 'https://secret-host.invalid/'})
    shadow = ShadowBlankMonitorService(config_file=tmp_path / 'shadow.json')
    shadow._config.update(enabled=True, dry_run=True, watcher_user_agent='secret-marker')
    shadow._events.appendleft({'type': 'probe', 'details': 'secret-event'})
    shadow._watched['original'] = {
        'channel_ref': _ref('channel', 42), 'watcher_state': 'connected',
        'current_program': {'title': 'Sports', 'url': 'secret-url'}, 'last_probe': 'secret-probe',
    }
    shadow.get_status = Mock(side_effect=AssertionError('full status requested'))
    with patch.object(udi, '_deduplicated_channels', wraps=udi._deduplicated_channels) as scan:
        with Flask(__name__).app_context():
            for _ in range(2):
                response, code = get_viewer_activity_status_response(
                    get_udi_manager=lambda: udi, get_shadow_monitor_service=lambda: shadow)
                assert code == 200
                data = response.get_json()
                assert data['shadow_monitor'] == {
                    'enabled': True, 'running': False, 'dry_run': True, 'watched_count': 1,
                    'last_event_type': 'probe',
                }
                assert data['total_real_clients'] == data['total_watcher_clients'] == 1
                assert data['channels'][0]['channel_name'] == 'Original'
                assert data['channels'][0]['current_program'] == {'title': 'Sports'}
                assert data['channels'][0]['watcher_state'] == 'connected'
                assert 'secret' not in str(data)
        assert PlaybackStabilityService._snapshots({'original': raw}, udi)[0]['channel_id'] == 42
        scan.assert_called_once_with()
