"""Playback evidence must be optional, bounded, persisted and conservative."""

import threading
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from apps.database.connection import get_session
from apps.database.models import PlaybackObservation
from apps.database.repositories.playback_stability_repository import PlaybackStabilityRepository
from apps.stream.playback_stability_tracker import PlaybackTracker
from apps.stream.playback_stability_service import HistoryQuery, PlaybackStabilityService, source_fingerprint
from apps.stream.checker.classification import CheckerClassificationMixin
from apps.api.playback_stability_handlers import playback_stability_config_response, playback_stability_status_response


def snapshot(stream_id=1, started_at=900, clients=('viewer',), total_bytes=100, channel_id=10, fingerprint='source'):
    return {'channel_uuid': 'uuid', 'channel_id': channel_id, 'stream_id': stream_id,
            'source_fingerprint': fingerprint, 'started_at': started_at, 'clients': frozenset(clients), 'total_bytes': total_bytes}


def observe(tracker, seconds, **kwargs):
    result = []
    for second in range(0, seconds + 1, 10):
        result.extend(tracker.consume([snapshot(total_bytes=100 + second, **kwargs)], 1000 + second, 10))
    return result


def test_normal_watch_persists_valid_duration_not_client_multiplier():
    tracker = PlaybackTracker()
    rows = observe(tracker, 60, clients=('one', 'two'))
    assert rows[-1]['observed_seconds'] == 60
    assert rows[-1]['samples'] == 6
    assert rows[-1]['stalls'] == rows[-1]['failovers'] == 0
    assert not any('clients' in row or 'session' in row or 'url' in row for row in rows)


@pytest.mark.parametrize('kind', ['end', 'new_session', 'viewer_changed', 'gap', 'counter_reset', 'channel_reused', 'url_changed'])
def test_normal_ends_resets_retunes_and_gaps_are_not_failures(kind):
    tracker = PlaybackTracker()
    rows = observe(tracker, 60)
    previous = tracker.legs['uuid']
    next_item = snapshot(total_bytes=200)
    now = 1070
    if kind == 'end':
        assert tracker.consume([], now, 10) == []
        assert not tracker.legs
        return
    if kind == 'new_session': next_item.update(started_at=1065, stream_id=2)
    if kind == 'viewer_changed': next_item.update(clients=frozenset({'new'}), stream_id=2)
    if kind == 'gap': now = 1200; next_item['stream_id'] = 2
    if kind == 'counter_reset': next_item['total_bytes'] = 0
    if kind == 'channel_reused': next_item.update(channel_id=11, stream_id=2)
    if kind == 'url_changed': next_item['source_fingerprint'] = 'different'
    tracker.consume([next_item], now, 10)
    assert previous.failovers == 0
    assert tracker.legs['uuid'].observed_seconds == 0
    assert rows[-1]['stalled_seconds'] == 0


def test_continuous_source_switch_is_a_single_failover_after_initial_tuning():
    tracker = PlaybackTracker()
    observe(tracker, 60)
    changed = tracker.consume([snapshot(stream_id=2, total_bytes=200)], 1070, 10)
    assert len(changed) == 1
    assert changed[0]['stream_id'] == 1
    assert changed[0]['failovers'] == 1
    after_switch = tracker.consume([snapshot(stream_id=2, total_bytes=300)], 1080, 10)[0]
    assert after_switch['failovers'] == 0
    assert after_switch['started_at'] == changed[0]['started_at'] == 900
    tracker = PlaybackTracker()
    observe(tracker, 10)
    assert tracker.consume([snapshot(stream_id=2)], 1020, 10) == []


def test_sustained_stall_has_grace_and_counts_once_until_recovery():
    tracker = PlaybackTracker()
    observe(tracker, 60)
    for now in (1070, 1080):
        row = tracker.consume([snapshot(total_bytes=160)], now, 10)[0]
        assert row['stalls'] == row['stalled_seconds'] == 0
    row = tracker.consume([snapshot(total_bytes=160)], 1090, 10)[0]
    assert row['stalls'] == 1 and row['stalled_seconds'] == 30
    row = tracker.consume([snapshot(total_bytes=160)], 1100, 10)[0]
    assert row['stalls'] == 1 and row['stalled_seconds'] == 40
    row = tracker.consume([snapshot(total_bytes=300)], 1110, 10)[0]
    assert row['stalled_seconds'] == 40
    for now in (1120, 1130, 1140): row = tracker.consume([snapshot(total_bytes=300)], now, 10)[0]
    assert row['stalls'] == 2 and row['stalled_seconds'] == 70


def test_long_watch_rotates_checkpoints_without_breaking_continuity():
    tracker = PlaybackTracker()
    rows = observe(tracker, 1250)
    final = {row['id']: row for row in rows}
    assert len(final) == 3
    assert {row['started_at'] for row in final.values()} == {900}
    assert sum(r['observed_seconds'] for r in final.values()) == 1250
    assert max(r['observed_seconds'] for r in final.values()) <= 600
    assert sum(r['samples'] for r in final.values()) == 125


def fake_udi():
    udi = Mock()
    udi.get_channels.return_value = [{'id': 10, 'uuid': 'uuid', 'auto_created_by_name': 'Teamarr'}]
    udi.get_channel_by_id.return_value = {'id': 10, 'streams': [1, 2]}
    udi.get_stream_by_id.side_effect = lambda sid: {'id': sid, 'name': f'Source {sid}', 'url': f'https://provider.invalid/{sid}'}
    udi._shadow_watcher_user_agent.return_value = 'CustomWatcher'
    udi._get_proxy_status.return_value = {'uuid': {'stream_id': 1, 'started_at': 900,
        'total_bytes': 100, 'clients': [{'client_id': 'viewer', 'user_agent': 'VLC'}]}}
    return udi


def service(enabled=True, repository=None):
    db = Mock()
    db.get_system_setting.return_value = {'enabled': enabled}
    db.set_system_setting.return_value = True
    clock = Mock(return_value=1000)
    udi = fake_udi()
    result = PlaybackStabilityService(db=db, repository=repository or PlaybackStabilityRepository(), get_udi=lambda: udi, clock=clock)
    return result, udi, clock


def test_defaults_and_disabled_upgrades_do_no_polling_or_writes():
    disabled, udi, _ = service(enabled=False)
    assert disabled.get_config()['enabled'] is False
    assert not disabled.start() and disabled._thread is None
    assert not disabled.run_once()
    assert disabled.scoring_snapshot(10) == {}
    assert disabled.get_status()['streams'] == []
    udi._get_proxy_status.assert_not_called()
    with get_session() as session:
        assert session.query(PlaybackObservation).count() == 0


@pytest.mark.parametrize('override', [
    {'clients': []}, {'clients': [{'client_id': 'watcher', 'user_agent': 'CustomWatcher/1.0'}]},
    {'clients': [{'client_id': 'probe', 'user_agent': 'StreamFlow/1.0'}]},
    {'clients': [{'client_id': 'unknown'}]}, {'clients': None, 'client_count': 1},
    {'total_bytes': None}, {'total_bytes': -1}, {'total_bytes': float('nan')},
    {'started_at': None}, {'started_at': float('inf')}, {'started_at': float('nan')},
    {'started_at': False}, {'started_at': '900'}, {'started_at': -1}, {'started_at': 1700000000000},
    {'stream_id': None},
])
def test_technical_unknown_or_malformed_playbacks_are_not_evidence(override):
    s, udi, _ = service()
    udi._get_proxy_status.return_value['uuid'].update(override)
    assert s.run_once()
    assert not s.tracker.legs


def test_teamarr_and_regular_streams_follow_identical_opt_in_rules():
    s, udi, clock = service()
    for offset in range(0, 611, 10):
        clock.return_value = 1000 + offset
        udi._get_proxy_status.return_value['uuid']['total_bytes'] = 100 + offset
        assert s.run_once()
    assert s.scoring_snapshot(10) == {1: 1.0}
    udi._get_proxy_status.assert_called_with(require_authoritative=True)
    status = s.get_status()
    assert status['streams'][0]['observed_seconds'] == 610
    assert status['streams'][0]['started_at'] == 900
    assert status['streams'][0]['eligible'] is True
    assert 'source_fingerprint' not in status['streams'][0]
    assert 'clients' not in str(status['streams']) and 'provider.invalid' not in str(status)


def test_history_reports_proxy_start_after_restart_and_later_session():
    s, udi, clock = service()
    playback = udi._get_proxy_status.return_value['uuid']
    for now, started_at in [(1000, 900), (1010, 900), (1020, 1019.5), (1030, 1019.5)]:
        playback.update(started_at=started_at, total_bytes=now)
        clock.return_value = now
        assert s.run_once()
    restarted, _, later = service()
    later.return_value = 1100
    row = restarted.get_status(history=HistoryQuery())['streams'][0]
    assert row['started_at'] == 1019.5
    assert row['last_seen'] == 1030
    assert row['observed_seconds'] == 20
    assert row['failovers'] == 0


def test_source_start_follows_latest_observation_across_overlapping_sessions_and_retention():
    repo = PlaybackStabilityRepository()
    base = dict(stream_id=1, source_fingerprint='url-hash', observed_seconds=30, samples=3)
    repo.save([dict(base, id='a', channel_id=1, last_seen=240, started_at=100),
               dict(base, id='b', channel_id=2, last_seen=230, started_at=190),
               dict(base, id='c', channel_id=3, last_seen=240, started_at=200, source_fingerprint='old')])

    def summary(cutoff):
        return next(r for r in repo.summaries(cutoff, aggregate_streams=True)
                    if r['source_fingerprint'] == 'url-hash')

    assert summary(229)['started_at'] == 100
    assert summary(231)['started_at'] == 100
    assert summary(231)['observed_seconds'] == 30
    repo.save([dict(base, id='b', channel_id=2, last_seen=240, started_at=190)])
    assert summary(231)['started_at'] == 190
    assert summary(231)['observed_seconds'] == 60
    repo.save([dict(base, id='legacy', channel_id=4, last_seen=250)])
    assert summary(231)['started_at'] is None


def test_status_identifies_same_named_sources_by_current_provider_without_exposing_account_data():
    repository = Mock()
    s, udi, _ = service(repository=repository)
    sources = {
        1: {'m3u_account_id': '3', 'm3u_account': 9},
        2: {'m3u_account': 4},
        3: {'m3u_account_id': None, 'm3u_account': '3'},
        4: {'m3u_account_id': 9},
        5: {'is_custom': True},
        6: {'m3u_account': True},
        7: {'m3u_account': 'invalid'},
        8: {'m3u_account': {'id': 4, 'name': 'Outdated'}},
    }
    streams = {sid: {**source, 'name': 'Sports', 'url': f'https://provider.invalid/{sid}'}
               for sid, source in sources.items()}
    udi.get_stream_by_id.side_effect = streams.get
    accounts = {3: {'name': 'North', 'password': 'private'}, 4: {'name': 'South'}}
    udi.get_m3u_account_by_id.side_effect = accounts.get
    repository.summaries.return_value = [
        {'stream_id': sid, 'source_fingerprint': source_fingerprint(stream), 'last_seen': 1000 - sid}
        for sid, stream in streams.items()
    ]

    with Flask(__name__).app_context():
        response, status = playback_stability_status_response(get_service=lambda: s)
    assert status == 200
    assert [(row['provider_id'], row['provider_name']) for row in response.json['streams']] == [
        (3, 'North'), (4, 'South'), (3, 'North'), (9, None),
        (None, None), (None, None), (None, None), (4, 'South'),
    ]
    assert udi.get_m3u_account_by_id.call_count == 3
    assert 'private' not in response.get_data(as_text=True)
    assert 'provider.invalid' not in response.get_data(as_text=True)
    accounts[3]['name'] = 'Renamed'
    assert s.get_status()['streams'][0]['provider_name'] == 'Renamed'


def test_idle_polls_skip_writes_and_retry_failed_hourly_cleanup(monkeypatch):
    repo = Mock()
    s, udi, clock = service(repository=repo)
    udi._get_proxy_status.return_value = {}
    for now in (1000, 1010, 1100, 4599):
        clock.return_value = now
        assert s.run_once()
    repo.save.assert_called_once_with([], 1000 - 14 * 86400)
    udi.get_channels.assert_not_called()
    clock.return_value = 4600
    repo.save.side_effect = RuntimeError('transient')
    assert not s.run_once()
    repo.save.side_effect = None
    clock.return_value = 4610
    assert s.run_once()
    assert repo.save.call_count == 3
    monkeypatch.setattr(s, 'start', lambda: True)
    s.update_config({'retention_days': 1})
    assert s.run_once()
    repo.save.assert_called_with([], 4610 - 86400)


def test_empty_cleanup_only_checks_expiry_and_never_commits():
    repo = PlaybackStabilityRepository()
    with patch('apps.database.repositories.playback_stability_repository.get_session') as get:
        repo.save([])
        get.assert_not_called()
        session = get.return_value.__enter__.return_value
        expired = session.query.return_value.filter.return_value
        expired.first.return_value = None
        repo.save([], 100)
        expired.delete.assert_not_called()
        session.commit.assert_not_called()


def test_cached_history_respects_earliest_checkpoint_expiry_and_writes(monkeypatch):
    repo = PlaybackStabilityRepository()
    ticks = Mock(return_value=10)
    monkeypatch.setattr('apps.database.repositories.playback_stability_repository.time',
                        Mock(monotonic=ticks))
    source = dict(channel_id=10, stream_id=1, source_fingerprint='url-hash', observed_seconds=300,
                  samples=30, stalled_seconds=0, stalls=0, failovers=0)
    repo.save([dict(source, id='a', last_seen=100), dict(source, id='b', last_seen=200)])
    with patch.object(repo, '_query', wraps=repo._query) as query:
        def history(cutoff):
            return repo.summaries(cutoff, aggregate_streams=True)[0]
        assert history(99)['eligible']
        assert history(100)['eligible']
        assert query.call_count == 1
        assert not history(101)['eligible']
        assert query.call_count == 2
        assert history(99)['eligible']
        assert query.call_count == 3
        ticks.return_value = 15
        assert history(99)['eligible']
        assert query.call_count == 4
        repo.save([dict(source, id='c', last_seen=220)])
        assert history(99)['samples'] == 90
        assert query.call_count == 5
        assert repo.summaries(99, stream_ids=[1], aggregate_streams=True)[0]['samples'] == 90
        assert query.call_count == 6


def test_history_limits_after_fingerprint_validation_and_rechecks_live_names():
    s, udi, _ = service()
    sources = {i: {'url': f'https://invalid.local/{i}', 'name': str(i), 'm3u_account_id': 3}
               for i in range(1, 206)}
    udi.get_stream_by_id.side_effect = sources.get
    udi.get_m3u_account_by_id.return_value = {'name': 'Provider'}
    s.repository.save([dict(id=str(i), channel_id=10, stream_id=i, last_seen=i,
                            source_fingerprint=source_fingerprint(stream), observed_seconds=600,
                            samples=60, stalled_seconds=0, stalls=0, failovers=0)
                       for i, stream in sources.items()])
    sources[205]['url'] = 'https://invalid.local/changed'
    del sources[204]
    status = s.get_status()
    assert status['total_streams'] == 203
    assert [row['stream_id'] for row in status['streams']] == list(range(203, 3, -1))
    sources[203]['name'] = 'New name'
    udi.get_m3u_account_by_id.return_value = {'name': 'Renamed provider'}
    sources[202]['url'] = 'https://invalid.local/other'
    status = s.get_status()
    assert status['total_streams'] == 202
    assert status['streams'][0]['stream_name'] == 'New name'
    assert status['streams'][0]['provider_name'] == 'Renamed provider'
    assert status['streams'][-1]['stream_id'] == 3

    # Older sources are searchable and sortable without changing the existing status cap.
    sources[1]['name'] = 'Archive'
    page = s.get_status(history=HistoryQuery(page=999))
    assert page['total_streams'] == page['matched_streams'] == 202
    assert page['page'] == 5 and page['page_size'] == 50
    assert [row['stream_id'] for row in page['streams']] == [2, 1]
    oldest = s.get_status(history=HistoryQuery(order='asc'))
    assert [row['stream_id'] for row in oldest['streams']] == list(range(1, 51))
    match = s.get_status(history=HistoryQuery(search=' archive ', page=2))
    assert match['total_streams'] == 202 and match['matched_streams'] == match['page'] == 1
    assert [row['stream_id'] for row in match['streams']] == [1]
    assert not s.get_status(history=HistoryQuery(search='205'))['streams']


def test_history_filters_and_sorts_displayed_sources_without_changing_their_evidence(monkeypatch):
    import apps.api.web_api as web
    s, udi, _ = service()
    monkeypatch.setattr(web, 'get_playback_stability_service', lambda: s)
    client = web.app.test_client()
    sources = {
        1: {'name': 'Zulu', 'm3u_account_id': 30},
        2: {'name': 'alpha', 'm3u_account_id': 2},
        3: {'name': 'ALPHA', 'm3u_account_id': 4},
        4: {'name': '', 'm3u_account_id': 2},
    }
    for sid, source in sources.items():
        source['url'] = f'https://private.invalid/{sid}'
    udi.get_stream_by_id.side_effect = sources.get
    accounts = {2: {'name': 'Blue', 'password': 'private'}, 4: {'name': 'amber'}}
    udi.get_m3u_account_by_id.side_effect = accounts.get
    s.repository.save([
        dict(id=str(sid), channel_id=1, stream_id=sid, last_seen=1000 - sid,
             started_at={2: 300, 3: 700, 4: 600}.get(sid),
             source_fingerprint=source_fingerprint(sources[sid]), observed_seconds=observed,
             samples=observed // 10, stalled_seconds=stalled, stalls=0, failovers=failovers)
        for sid, observed, stalled, failovers in [(1, 60, 0, 0), (2, 600, 600, 10),
                                                 (3, 1200, 9.4, 2), (4, 900, 9.2, 0)]
    ])
    original = s.get_status()

    def ids(**query):
        response = client.post('/api/playback-stability/history', json=query)
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert 'private' not in body and 'source_fingerprint' not in body
        data = response.json
        assert data['total_streams'] == 4 and data['page'] == 1
        assert data['matched_streams'] == len(data['streams'])
        return [row['stream_id'] for row in data['streams']]

    assert ids() == [1, 2, 3, 4]
    udi.get_m3u_account_by_id.reset_mock()
    assert ids(search='  BLue (2) ') == [2, 4]
    assert udi.get_m3u_account_by_id.call_count == 3
    assert ids(search='(30)') == ids(search='unknown') == [1]
    assert ids(search='stream 4') == [4]
    assert ids(search='aLpHa', sort='provider', order='asc') == [3, 2]
    assert ids(search='private') == ids(search='.*') == []
    assert ids(sort='stream_name', order='asc') == [2, 3, 4, 1]
    assert ids(sort='started_at') == [3, 4, 2, 1]
    assert ids(sort='started_at', order='asc') == [2, 4, 3, 1]
    assert ids(sort='observed_seconds') == [3, 4, 2, 1]
    assert ids(sort='stalled_seconds', order='asc') == [1, 4, 3, 2]
    assert ids(sort='failovers') == [2, 3, 1, 4]
    assert ids(sort='score') == [4, 3, 2, 1]
    assert ids(sort='score', order='asc') == [2, 3, 4, 1]
    assert s.get_status() == original
    udi._get_proxy_status.assert_not_called()
    s.db.set_system_setting.assert_not_called()


def test_history_validates_before_accessing_data_and_never_echoes_search(monkeypatch, caplog):
    import apps.api.web_api as web
    get_service = Mock()
    monkeypatch.setattr(web, 'get_playback_stability_service', get_service)
    client = web.app.test_client()
    for payload in (None, [], {'search': 1}, {'search': 'sensitive' * 18}, {'page': True},
                    {'page': 0}, {'page': -1}, {'page': 1.5}, {'page': '2'}, {'page_size': 500},
                    {'sort': 'source_fingerprint'}, {'sort': {}}, {'order': 'invalid'}):
        response = client.post('/api/playback-stability/history', json=payload)
        assert response.status_code == 400
        assert response.json['code'] == 'invalid_playback_stability_query'
        assert 'sensitive' not in response.get_data(as_text=True)
    assert 'sensitive' not in caplog.text
    get_service.assert_not_called()


def test_api_failure_and_resume_never_bridge_the_unknown_interval():
    s, udi, clock = service()
    assert s.run_once()
    clock.return_value = 1010
    udi._get_proxy_status.return_value['uuid']['total_bytes'] = 200
    assert s.run_once()
    udi._get_proxy_status.side_effect = RuntimeError('credentials must not leak')
    clock.return_value = 1020
    assert not s.run_once()
    assert s.scoring_snapshot(10) == {} and not s.tracker.legs
    assert 'credentials' not in str(s.get_status())
    udi._get_proxy_status.side_effect = None
    clock.return_value = 1030
    assert s.run_once()
    assert s.tracker.legs['uuid'].observed_seconds == 0
    assert s.get_status()['streams'][0]['observed_seconds'] == 10


def test_disable_during_a_poll_fences_all_pending_writes():
    repository = Mock()
    s, udi, _ = service(repository=repository)
    entered = threading.Event()
    finish = threading.Event()
    def delayed(**kwargs):
        entered.set()
        assert finish.wait(2)
        return fake_udi()._get_proxy_status.return_value
    udi._get_proxy_status.side_effect = delayed
    thread = threading.Thread(target=s.run_once)
    thread.start()
    assert entered.wait(2)
    s.update_config({'enabled': False})
    finish.set()
    thread.join(2)
    assert not thread.is_alive()
    repository.save.assert_not_called()


def test_restart_keeps_only_confirmed_history_and_never_invents_a_failure():
    s, udi, clock = service()
    assert s.run_once()
    clock.return_value = 1010
    udi._get_proxy_status.return_value['uuid']['total_bytes'] = 200
    assert s.run_once()
    restarted, _, later = service()
    later.return_value = 1050
    assert restarted.run_once()
    assert restarted.get_status()['streams'][0]['observed_seconds'] == 10
    assert restarted.get_status()['streams'][0]['failovers'] == 0


def test_old_and_changed_sources_cannot_inherit_a_stability_score():
    s, udi, clock = service()
    assert s.run_once()
    clock.return_value = 1010
    udi._get_proxy_status.return_value['uuid']['total_bytes'] = 200
    assert s.run_once()
    udi.get_stream_by_id.side_effect = lambda sid: {'url': 'https://different.invalid/new'}
    assert s.scoring_snapshot(10) == {} and s.get_status()['streams'] == []
    clock.return_value = 1000 + 15 * 86400
    assert s.run_once()
    with get_session() as session:
        assert session.query(PlaybackObservation).count() == 0


@pytest.mark.parametrize('payload', [{'enabled': 'true'}, {'enabled': 1}, {'retention_days': 31}, {'retention_days': True},
                                      {'poll_interval_seconds': 1}, {'poll_interval_seconds': 5.5}, {'unknown': True}, None])
def test_invalid_settings_cannot_overwrite_config(payload):
    s, _, _ = service(enabled=False)
    with pytest.raises(ValueError): s.update_config(payload)
    s.db.set_system_setting.assert_not_called()
    assert not s.get_config()['enabled']


def test_cross_channel_history_aggregates_only_the_same_source():
    repository = PlaybackStabilityRepository()
    fingerprint = source_fingerprint(fake_udi().get_stream_by_id(1))
    rows = [dict(id=str(cid), channel_id=cid, stream_id=1, source_fingerprint=fingerprint,
                 last_seen=1000, observed_seconds=300, stalled_seconds=30, samples=30, stalls=1, failovers=0) for cid in (10, 11)]
    repository.save(rows, 0)
    s, _, _ = service(repository=repository)
    assert s.run_once()
    assert s.scoring_snapshot(10) == {1: 0.9}
    assert s.get_status()['streams'][0]['eligible'] is True


class Scorer(CheckerClassificationMixin):
    config = {'scoring.weights': {'bitrate': .4, 'resolution': .35, 'fps': .15, 'codec': .1, 'hdr': 0}}
    def _is_stream_dead(self, data): return data.get('dead', False), 'offline'
    def _bitrate_payload_value(self, value): return value


def quality():
    return {'stream_id': 1, 'bitrate_kbps': 8000, 'resolution': '3840x2160', 'fps': 60, 'video_codec': 'hevc'}


@pytest.mark.parametrize('weights', [None, {}, {'use_playback_stability': False}, {'use_playback_stability': True},
    {'use_playback_stability': True, '_playback_stability': {2: 0}},
    {'use_playback_stability': True, '_playback_stability': {1: None}},
    {'use_playback_stability': True, '_playback_stability': {1: 1}},
    {'use_playback_stability': True, '_playback_stability': {1: 0}, 'playback_stability_weight': 0}])
def test_absent_disabled_unobserved_or_stable_history_is_exactly_neutral(weights):
    scorer = Scorer()
    base = scorer._calculate_stream_score(quality(), scoring_weights=None if weights is None else {})
    assert scorer._calculate_stream_score(quality(), scoring_weights=weights) == base


def test_unstable_history_deduction_is_bounded_and_dead_streams_stay_dead():
    scorer = Scorer()
    weights = {'use_playback_stability': True, 'playback_stability_weight': .2, '_playback_stability': {1: 0}}
    base = scorer._calculate_stream_score(quality(), scoring_weights={})
    assert scorer._calculate_stream_score(quality(), scoring_weights=weights) == round(base * .8, 2)
    assert scorer._calculate_stream_score({**quality(), 'dead': True}, scoring_weights=weights) == 0


def test_scoring_loads_one_snapshot_and_drops_injected_profile_evidence(monkeypatch):
    from apps.stream import playback_stability_service as module
    s = Mock()
    s.scoring_snapshot.return_value = {1: .5}
    monkeypatch.setattr(module, 'get_playback_stability_service', lambda: s)
    weights = {'use_playback_stability': True, '_playback_stability': {1: 0}}
    prepared = Scorer()._prepare_playback_scoring(weights, 10)
    for _ in range(10): Scorer()._calculate_stream_score(quality(), scoring_weights=prepared)
    s.scoring_snapshot.assert_called_once_with(10)
    assert prepared['_playback_stability'] == {1: .5}
    assert weights['_playback_stability'] == {1: 0}


def test_api_returns_errors_without_secrets_and_validates_payloads():
    s, _, _ = service(enabled=False)
    with Flask(__name__).app_context():
        response, status = playback_stability_config_response(method='PUT', payload={'enabled': 'yes'}, get_service=lambda: s)
        assert status == 400
        response, status = playback_stability_config_response(method='GET', get_service=lambda: s)
        assert status == 200 and response.json['enabled'] is False
        response, status = playback_stability_status_response(get_service=lambda: s)
        assert status == 200 and response.json['streams'] == []


def test_profile_roundtrip_keeps_scoring_opt_in_and_legacy_profiles_unchanged():
    from apps.automation.automation_config_manager import AutomationConfigManager
    manager = AutomationConfigManager()
    legacy = manager.create_profile({'name': 'Legacy', 'scoring_weights': {'bitrate': .4}})
    assert 'use_playback_stability' not in manager.get_profile(legacy)['scoring_weights']
    weights = {'bitrate': .4, 'use_playback_stability': True, 'playback_stability_weight': .2}
    assert manager.update_profile(legacy, {'scoring_weights': weights})
    assert manager.get_profile(legacy)['scoring_weights'] == weights


def test_settings_persist_across_service_reconstruction_and_stop_stays_off(monkeypatch):
    from apps.database.manager import get_db_manager
    monkeypatch.setattr(PlaybackStabilityService, 'start', lambda self: True)
    s = PlaybackStabilityService(get_udi=fake_udi)
    assert s.update_config({'enabled': True, 'retention_days': 7})['enabled'] is True
    assert PlaybackStabilityService(get_udi=fake_udi).get_config()['retention_days'] == 7
    s.update_config({'enabled': False})
    s.stop()
    assert get_db_manager().get_system_setting('playback_stability')['enabled'] is False


def test_real_flask_routes_cover_configuration_validation_and_history(monkeypatch):
    import apps.api.web_api as web
    s, _, _ = service(enabled=False)
    monkeypatch.setattr(web, 'get_playback_stability_service', lambda: s)
    client = web.app.test_client()
    assert client.get('/api/playback-stability/config').json['enabled'] is False
    assert client.put('/api/playback-stability/config', json={'enabled': 'invalid'}).status_code == 400
    assert client.put('/api/playback-stability/config', json={'retention_days': 7}).json['retention_days'] == 7
    assert client.get('/api/playback-stability/status').json['streams'] == []
    history = client.post('/api/playback-stability/history', json={'search': 'a' * 160, 'page': 3}).json
    assert history['enabled'] is False and history['streams'] == []
    assert history['matched_streams'] == history['total_streams'] == 0
    assert history['page'] == 1


def test_stale_polls_cannot_supply_scoring_evidence():
    s, _, clock = service()
    assert s.run_once()
    clock.return_value = 1030
    assert s.scoring_snapshot(10) == {}
    assert s.get_status()['recording'] is False


def test_score_labels_are_cleared_when_stability_is_disabled():
    data = {**quality(), 'playback_stability_score': 0}
    Scorer()._calculate_stream_score(data)
    assert 'playback_stability_score' not in data


def test_history_sample_count_and_duration_are_both_required():
    repository = PlaybackStabilityRepository()
    fingerprint = source_fingerprint(fake_udi().get_stream_by_id(1))
    for duration, samples in ((600, 59), (599, 60), (600, 60)):
        repository.save([dict(id='one', channel_id=10, stream_id=1, source_fingerprint=fingerprint,
                             last_seen=1000, observed_seconds=duration, stalled_seconds=0,
                             samples=samples, stalls=0, failovers=0)], 0)
        row = repository.summaries(0, aggregate_streams=True)[0]
        assert row['eligible'] == (duration >= 600 and samples >= 60)


def test_legacy_retry_baseline_is_neutral_without_source_evidence():
    # Retry classification historically uses global weights even in a profile.
    # Its passive deduction must not accidentally replace those weights.
    baseline = Scorer()._calculate_stream_score(quality())
    weights = {'bitrate': 0, 'resolution': 0, 'fps': 0, 'codec': 0,
               'use_playback_stability': True, '_playback_stability': {2: 0}}
    assert Scorer()._apply_playback_stability_score(baseline, quality(), weights) == baseline
    weights['_playback_stability'] = {1: 0}
    assert Scorer()._apply_playback_stability_score(baseline, quality(), weights) == baseline * .85
