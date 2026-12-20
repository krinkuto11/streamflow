"""Delta refresh keeps a usable inventory when Dispatcharr replies are incomplete."""

import json
from datetime import datetime, timedelta
from unittest.mock import Mock, call, patch

import pytest
import requests

from apps.udi import manager
from apps.udi.fetcher import ChannelBatch, FetchResult, UDIFetcher
from apps.background.scheduling_workers import udi_refresh_processor_loop


CHANNELS = set(range(1, 21))
STREAMS = set(range(101, 141))


def stream(key):
    return {'id': key, 'm3u_account_id': 7, 'url': f'http://test.invalid/{key}'}


def channel(key):
    return {'id': key, 'channel_group_id': 3, 'streams': [101, 102, 103]}


@pytest.fixture
def udi(monkeypatch):
    monkeypatch.setattr(manager, 'get_dispatcharr_config', Mock())
    m = manager.UDIManager()
    m._network_ready = m._initialized = True
    m._last_refresh_time = datetime.now() - timedelta(minutes=5)
    m._channels_cache = [channel(i) for i in sorted(CHANNELS)]
    m._streams_cache = [stream(i) for i in sorted(STREAMS)]
    m._build_indexes()
    m._get_managed_hidden_channel_ids = Mock(return_value=set())
    m.fetcher = Mock()
    m.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS, 'streams': STREAMS}
    m.fetcher.fetch_channels_by_ids.side_effect = lambda ids: [channel(i) for i in ids]
    m.fetcher.fetch_streams_by_ids.side_effect = lambda ids: [stream(i) for i in ids]
    m.fetcher.get_api_timing_summary.return_value = {}
    return m


def status(udi):
    return udi.get_observability_status()['init_progress']['delta_sync']


def stage_full_refresh(udi, streams, channels):
    udi.fetcher.fetch_streams.return_value = FetchResult(streams, len(streams))
    udi.fetcher.fetch_channels.return_value = FetchResult(channels, len(channels))
    udi.fetcher.fetch_logos.return_value = FetchResult([], 0)
    udi.fetcher.fetch_channel_groups.return_value = []
    udi.fetcher.fetch_m3u_accounts.return_value = []
    udi.fetcher.fetch_channel_profiles.return_value = []


def test_lost_middle_chunk_retries_only_missing_then_publishes_all(udi):
    inventory = {'channels': CHANNELS | {21}, 'streams': (STREAMS - {101, 102}) | set(range(141, 147))}
    fetcher = UDIFetcher.__new__(UDIFetcher)
    fetcher.base_url = 'http://test.invalid'
    fetcher._BULK_CHUNK = 2
    fetcher._post_url = Mock(side_effect=[
        [stream(141), stream(142)], None, [stream(146), stream(145)], [stream(143), stream(144)],
    ])
    udi.fetcher.fetch_all_ids.return_value = inventory
    udi.fetcher.fetch_streams_by_ids.side_effect = fetcher.fetch_streams_by_ids
    old_channel = udi._channels_by_id[1]
    assert udi.refresh_delta()
    assert [c.args[1]['ids'] for c in fetcher._post_url.call_args_list] == [
        [141, 142], [143, 144], [145, 146], [143, 144],
    ]
    assert udi._valid_stream_ids == inventory['streams']
    assert set(udi._stream_account_id) == inventory['streams']
    assert {row['id'] for row in udi._streams_by_account_id[7]} == inventory['streams']
    assert stream(101)['url'] not in udi._streams_by_url
    assert udi._streams_by_url[stream(143)['url']] is udi._streams_by_id[143]
    assert old_channel['streams'] == [101, 102, 103]
    assert udi._channels_by_id[1]['streams'] == [103]
    assert udi._channels_by_id[21]['streams'] == [103]
    assert udi._channels_by_group_id[3][-1] is udi._channels_by_id[21]
    assert not status(udi)['degraded']


def test_unresolved_gap_keeps_all_caches_until_successful_tick(udi):
    desired = {'channels': (CHANNELS - {2}) | {21}, 'streams': (STREAMS - {101}) | {141, 142}}
    udi.fetcher.fetch_all_ids.return_value = desired
    udi.fetcher.fetch_streams_by_ids.side_effect = [[stream(141)], [], [stream(141), stream(142)]]
    previous = udi._streams_cache, udi._channels_cache
    assert not udi.refresh_delta()
    assert udi.fetcher.fetch_streams_by_ids.call_args_list == [call([141, 142]), call([142])]
    assert udi._streams_cache is previous[0] and udi._channels_cache is previous[1]
    assert udi._valid_stream_ids == STREAMS
    assert set(udi._channels_by_id) == CHANNELS
    assert udi._channels_by_id[1]['streams'] == [101, 102, 103]
    assert status(udi)['reason'] == 'incomplete_inventory'
    assert status(udi)['age_seconds'] >= 300
    assert udi.refresh_delta()
    assert udi._valid_stream_ids == desired['streams']
    assert set(udi._channels_by_id) == desired['channels']
    assert status(udi)['reason'] is None
    assert not status(udi)['degraded']


@pytest.mark.parametrize('bad', [
    [141, 141], [141, 999], [True, 142], [141.0, 142], [None, 142],
])
def test_bad_stream_batch_does_not_pass_on_row_count_alone(udi, bad):
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS - {1}, 'streams': STREAMS | {141, 142}}
    udi.fetcher.fetch_streams_by_ids.side_effect = [[{'id': key} for key in bad]]
    assert not udi.refresh_delta()
    assert udi._valid_stream_ids == STREAMS
    assert set(udi._channels_by_id) == CHANNELS
    assert status(udi)['reason'] == 'invalid_batch'


@pytest.mark.parametrize('bad', [[True], [1.5], [0], [-1], [1, '1'], [1, None], {'id': 42}])
def test_fetch_rejects_malformed_id_lists(bad):
    fetcher = UDIFetcher.__new__(UDIFetcher)
    fetcher.base_url = 'http://test.invalid'
    fetcher._fetch_url = Mock(return_value=bad)
    assert fetcher.fetch_all_ids() == {}
    assert fetcher.fetch_channel_ids() is None


@pytest.mark.parametrize('inventory', [{}, {'channels': CHANNELS}, {'streams': STREAMS}])
def test_missing_endpoint_never_means_empty_inventory(udi, inventory):
    udi.fetcher.fetch_all_ids.return_value = inventory
    assert not udi.refresh_delta()
    assert udi._valid_stream_ids == STREAMS
    assert set(udi._channels_by_id) == CHANNELS
    assert status(udi)['reason'] == 'id_list_unavailable'
    udi.fetcher.fetch_streams.assert_not_called()


def test_addition_removed_during_load_is_reconciled_without_full_refresh(udi):
    udi.fetcher.fetch_all_ids.side_effect = [
        {'channels': CHANNELS | {21, 22}, 'streams': STREAMS | {141}},
        {'channels': CHANNELS | {21}, 'streams': STREAMS | {141}},
    ]
    udi.fetcher.fetch_channels_by_ids.side_effect = [[channel(21)], []]
    assert udi.refresh_delta()
    assert udi.fetcher.fetch_channels_by_ids.call_args_list == [call([21, 22]), call([22])]
    assert udi.fetcher.fetch_all_ids.call_count == 2
    assert set(udi._channels_by_id) == CHANNELS | {21}
    assert udi._valid_stream_ids == STREAMS | {141}


@pytest.mark.parametrize('key', [21, 2], ids=['new', 'managed-hidden'])
def test_addition_removed_during_load_is_stripped_from_channel_streams(udi, key):
    protected = {key} if key in CHANNELS else set()
    visible = (CHANNELS | {key}) - protected
    udi._get_managed_hidden_channel_ids.return_value = protected
    udi.fetcher.fetch_all_ids.side_effect = [
        {'channels': visible, 'streams': STREAMS | {141}},
        {'channels': visible, 'streams': STREAMS},
    ]
    incoming = dict(channel(key), streams=[101, 141])
    udi.fetcher.fetch_channels_by_ids.side_effect = [[incoming]]
    udi.fetcher.fetch_streams_by_ids.side_effect = [[], []]

    assert udi.refresh_delta()
    assert udi.fetcher.fetch_streams_by_ids.call_args_list == [call([141]), call([141])]
    assert udi._valid_stream_ids == STREAMS
    assert udi._channels_by_id[key]['streams'] == [101]
    assert incoming['streams'] == [101, 141]
    assert not status(udi)['degraded']


def test_other_inventory_changes_require_a_new_tick(udi):
    udi.fetcher.fetch_all_ids.side_effect = [
        {'channels': CHANNELS | {21}, 'streams': STREAMS | {141}},
        {'channels': CHANNELS, 'streams': STREAMS | {142}},
    ]
    udi.fetcher.fetch_channels_by_ids.side_effect = [[], []]
    assert not udi.refresh_delta()
    assert udi._valid_stream_ids == STREAMS
    assert status(udi)['reason'] == 'incomplete_inventory'


def test_unreachable_managed_hidden_channel_stays_and_blocks_other_deletions(udi):
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS - {2, 4}, 'streams': STREAMS - {101}}
    udi.fetcher.fetch_channels_by_ids.side_effect = [[], []]
    assert not udi.refresh_delta()
    assert set(udi._channels_by_id) == CHANNELS
    assert udi._valid_stream_ids == STREAMS
    assert status(udi)['reason'] == 'hidden_channels_unavailable'


@pytest.mark.parametrize('first_response', [
    'deleted', 'timeout', 'proxy', 'missing_route', 'malformed', 'redirect', 'forbidden',
])
def test_hidden_removal_requires_two_explicit_detail_404s(udi, monkeypatch, first_response):
    # Legacy tests may also load udi.fetcher. Bind the test doubles and the
    # class to the same module object regardless of test collection order.
    from apps.udi import fetcher as fetcher_module

    fetcher = fetcher_module.UDIFetcher.__new__(fetcher_module.UDIFetcher)
    fetcher.base_url = 'http://test.invalid'
    fetcher._record_request_timing = Mock()
    udi.fetcher.fetch_channels_by_ids.side_effect = fetcher.fetch_channels_by_ids
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS - {2}, 'streams': STREAMS - {101}}

    def reply(kind):
        if kind == 'timeout':
            return requests.Timeout()
        response = requests.Response()
        response.url = 'http://test.invalid/api/channels/channels/2/'
        response.status_code = 403 if kind == 'forbidden' else 404
        response.headers['Content-Type'] = 'text/html' if kind == 'proxy' else 'application/json'
        response._content = b'{"detail":"No Channel matches the given query."}'
        if kind == 'missing_route':
            response._content = b'{"detail":"Not found."}'
        if kind == 'malformed':
            response._content = b'{'
        if kind == 'redirect':
            response.history = [requests.Response()]
        return response

    get = Mock(side_effect=[reply(first_response), reply('deleted')])
    monkeypatch.setattr(fetcher_module, '_get_auth_headers', Mock(return_value={}))
    monkeypatch.setattr(fetcher_module, 'GET_RETRY_ATTEMPTS', 1)
    monkeypatch.setattr(fetcher_module, 'http_transport', Mock(get=get))
    confirmed = first_response == 'deleted'
    assert udi.refresh_delta() is confirmed
    assert get.call_count == 2
    assert set(udi._channels_by_id) == (CHANNELS - {2} if confirmed else CHANNELS)
    assert udi._valid_stream_ids == (STREAMS - {101} if confirmed else STREAMS)
    assert status(udi)['degraded'] is not confirmed


@pytest.mark.parametrize('refresh', ['refresh_delta', 'refresh_all', 'refresh_channels'])
@pytest.mark.parametrize('detail_missing', [True, False])
def test_full_refresh_requires_explicit_404_for_deleted_hidden_channel(udi, refresh, detail_missing):
    visible = CHANNELS - {2}
    desired = set(range(101, 161))  # Force guarded full refresh for refresh_delta.
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_all_ids.return_value = {'channels': visible, 'streams': desired}
    udi.fetcher.fetch_channel_ids.return_value = visible
    stage_full_refresh(udi, [stream(i) for i in desired], [channel(i) for i in visible])
    batch = ChannelBatch()
    if detail_missing:
        batch.not_found.add(2)
    udi.fetcher.fetch_channels_by_ids.side_effect = [batch]
    assert getattr(udi, refresh)() is detail_missing
    assert set(udi._channels_by_id) == (visible if detail_missing else CHANNELS)
    assert udi._valid_stream_ids == (desired if detail_missing and refresh != 'refresh_channels' else STREAMS)


def test_guard_keeps_original_visible_id_even_if_missing_during_full_refresh(udi):
    desired = set(range(101, 161))
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_all_ids.side_effect = [
        {'channels': CHANNELS, 'streams': desired},
        {'channels': CHANNELS - {2}, 'streams': desired},
    ]
    stage_full_refresh(udi, [stream(i) for i in desired], [channel(i) for i in CHANNELS - {2}])
    batch = ChannelBatch()
    batch.not_found.add(2)
    udi.fetcher.fetch_channels_by_ids.side_effect = [batch]
    assert not udi.refresh_delta()
    assert set(udi._channels_by_id) == CHANNELS
    assert udi._valid_stream_ids == STREAMS
    assert status(udi)['reason'] == 'full_refresh_failed'


@pytest.mark.parametrize('inventory', [None, CHANNELS])
def test_hidden_detail_404_needs_an_inventory_omitting_the_id(udi, inventory):
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_channel_ids.return_value = inventory
    stage_full_refresh(udi, [], [channel(i) for i in CHANNELS - {2}])
    batch = ChannelBatch()
    batch.not_found.add(2)
    udi.fetcher.fetch_channels_by_ids.side_effect = lambda ids: batch
    assert not udi.refresh_channels()
    assert set(udi._channels_by_id) == CHANNELS


def test_unchanged_hidden_rows_are_read_without_reindexing(udi):
    udi._get_managed_hidden_channel_ids.return_value = {2}
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS - {2}, 'streams': STREAMS}
    streams, channels = udi._streams_by_id, udi._channels_by_id
    assert udi.refresh_delta()
    udi.fetcher.fetch_channels_by_ids.assert_called_once_with([2])
    assert udi._streams_by_id is streams
    assert udi._channels_by_id is channels
    udi.fetcher.fetch_channels_by_ids.side_effect = [[dict(channel(2), name='Updated')]]
    assert udi.refresh_delta()
    assert udi._streams_by_id is streams
    assert udi._channels_by_id[2]['name'] == 'Updated'


def test_writer_during_read_wins_and_suppresses_stale_delta(udi):
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS, 'streams': STREAMS | {141}}
    def change_during_read(ids):
        udi.update_channel(3, dict(channel(3), name='Newer'))
        return [stream(141)]
    udi.fetcher.fetch_streams_by_ids.side_effect = change_during_read
    assert not udi.refresh_delta()
    assert udi._channels_by_id[3]['name'] == 'Newer'
    assert udi._valid_stream_ids == STREAMS
    assert status(udi)['reason'] == 'inventory_changed'


def test_connection_change_discards_in_flight_inventory(udi, monkeypatch):
    def change_connection():
        monkeypatch.setattr(manager.gate, 'generation', manager.gate.generation + 1)
        return {'channels': CHANNELS, 'streams': STREAMS - {101}}
    udi.fetcher.fetch_all_ids.side_effect = change_connection
    assert not udi.refresh_delta()
    assert udi._valid_stream_ids == STREAMS
    assert status(udi)['reason'] == 'inventory_changed'


def test_recovery_via_full_refresh_clears_delta_warning(udi):
    udi.fetcher.fetch_all_ids.side_effect = RuntimeError('private request')
    assert not udi.refresh_delta()
    assert 'private request' not in json.dumps(status(udi))
    udi.fetcher.fetch_all_ids.side_effect = None
    stage_full_refresh(udi, [stream(i) for i in STREAMS], [channel(i) for i in CHANNELS])
    assert udi.refresh_all()
    assert not status(udi)['degraded']


@pytest.mark.parametrize('bad_stream,bad_channel', [
    (None, None), (42, None), (101, None), (160.0, None), (None, True),
])
def test_large_change_uses_full_refresh_with_original_inventory_guard(udi, bad_stream, bad_channel):
    desired = set(range(101, 161))
    udi.fetcher.fetch_all_ids.return_value = {'channels': CHANNELS - {20}, 'streams': desired}
    udi._get_managed_hidden_channel_ids.return_value = {20}
    rows = [stream(i) for i in sorted(desired)]
    if bad_stream is not None:
        rows[-1] = stream(bad_stream)
    channels = [channel(i) for i in range(1, 20)]
    if bad_channel is not None:
        channels[0] = channel(bad_channel)
    stage_full_refresh(udi, rows, channels)
    udi.set_automation_busy()
    try:
        valid = bad_stream is None and bad_channel is None
        assert udi.refresh_delta() is valid
        assert udi.is_automation_busy()
        assert udi._valid_stream_ids == (desired if valid else STREAMS)
        assert set(udi._channels_by_id) == CHANNELS
        assert status(udi)['degraded'] is not valid
    finally:
        udi.clear_automation_busy()


def test_worker_reports_failed_delta_and_retries_on_next_tick():
    scheduler, manager_mock, wake, logger = Mock(), Mock(), Mock(), Mock()
    scheduler.get_udi_refresh_schedule.return_value = {'type': 'interval', 'value': 60}
    manager_mock.get_udi_refresh_last_run.return_value = datetime.now()
    manager_mock.is_network_ready.return_value = True
    manager_mock.is_automation_busy.return_value = False
    manager_mock.refresh_delta.side_effect = [False, True]
    with patch('apps.stream.stream_checker_service.get_stream_checker_service') as checker:
        checker.return_value.get_status.return_value = {}
        udi_refresh_processor_loop(
            is_running=Mock(side_effect=[True, True, False]),
            get_wake_event=lambda: wake,
            get_scheduling_service=lambda: scheduler,
            get_udi_manager=lambda: manager_mock,
            logger=logger,
        )
    assert manager_mock.refresh_delta.call_count == 2
    logger.warning.assert_called_once()
    assert 'retry' in logger.warning.call_args.args[0]
    manager_mock.set_udi_refresh_last_run.assert_not_called()


def test_marker_cached_only_for_unchanged_revision(udi, monkeypatch, tmp_path):
    path = tmp_path / 'marker.json'
    monkeypatch.setattr(manager, 'SHADOW_MONITOR_CONFIG_FILE', path)
    path.write_text('{"watcher_user_agent":"First"}', encoding='utf-8')
    with patch.object(manager.json, 'load', wraps=json.load) as reads:
        assert udi._shadow_watcher_user_agent() == 'First'
        assert udi._shadow_watcher_user_agent() == 'First'
        assert reads.call_count == 1
        other = tmp_path / 'replacement.json'
        other.write_text('{"watcher_user_agent":"Other"}', encoding='utf-8')
        other.replace(path)
        assert udi._shadow_watcher_user_agent() == 'Other'
        path.unlink()
        assert udi._shadow_watcher_user_agent() == manager.SHADOW_MONITOR_DEFAULT_USER_AGENT
        path.write_text('not json', encoding='utf-8')
        assert udi._shadow_watcher_user_agent() == manager.SHADOW_MONITOR_DEFAULT_USER_AGENT
        path.write_text('{"watcher_user_agent":"First"}', encoding='utf-8')
        assert udi._shadow_watcher_user_agent() == 'First'
