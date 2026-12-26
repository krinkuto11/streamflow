"""Verify that saved evidence replays the real checker without a new probe or write."""

from copy import deepcopy
import json
from threading import RLock
from unittest.mock import Mock

from flask import Flask
import pytest
from sqlalchemy import event

from apps.api.score_preview_handlers import score_channels_response, score_preview_response
from apps.automation.full_check import FullCheck, project
from apps.database import connection
from apps.database.models import AutomationProfile, Channel, ChannelHealth, Run, Stream
from apps.stream.checker.score_inputs import project_inputs
from apps.stream.checker.score_replay import replay
from apps.udi.manager import UDIManager
from backend.tests.test_full_check_overlap import batch  # noqa: F401
from backend.tests.test_scheduled_period_stream_assignments import period_run  # noqa: F401


def _sample(batch, **checking):
    batch.selected[1] = '8'
    batch.profile['stream_checking'].update(checking)
    batch.profile['scoring_weights'] = {'bitrate': 0.4, 'resolution': 0.35}
    batch.streams[11]['m3u_account_id'] = 2
    result = batch.run(ids=[1])[1]
    saved = result['score_inputs']
    assert saved['order'] == batch.writes[-1][1]
    assert project({'score_inputs': saved}) == {'score_inputs': saved}
    assert project_inputs(json.loads(json.dumps(saved))) == saved
    return saved


@pytest.mark.parametrize('mode, order, criterion', [
    ('quality', [12, 11], 'score'), ('equal', [12, 11], 'score'),
    ('playlist_score', [11, 12], 'playlist'), ('score_playlist', [12, 11], 'score'),
    ('absolute', [11, 12], 'playlist'), ('same_resolution', [11, 12], 'playlist'),
])
def test_real_decisions_replay_without_checker_calls(batch, mode, order, criterion):
    saved = _sample(batch, m3u_priority_mode=mode, m3u_priority=['2', '1'])
    snapshot = deepcopy(saved)
    result = replay(saved, saved['profile'])
    assert result['status'] == 'ok'
    assert result['order'] == saved['order'] == order
    assert [row['decided_by'] for row in result['rows']] == [criterion, criterion]
    assert [row['compared_to'] for row in result['rows']] == order[::-1]
    assert len(batch.calls) == 2 and len(batch.writes) == 1
    assert saved == snapshot


def test_tie_threshold_recovery_and_limits_include_hidden_candidates(batch):
    saved = _sample(batch, stream_limit=1)
    assert saved['order'] == [12]
    rules = deepcopy(saved['profile'])
    rules['stream_checking'].update(stream_limit=0, min_bitrate=5000, remove_dead_streams=True)
    report = replay(saved, rules)
    assert report['order'] == [12]
    assert report['rows'][1]['reason'] == 'bitrate_below_threshold'
    assert report['rows'][1]['decided_by'] == 'removed'
    rules['stream_checking'].update(min_bitrate=0, allow_revive=False, remove_dead_streams=False)
    saved['was_dead'] = [11]
    rules['scoring_weights'].update(bitrate=0)
    report = replay(saved, rules)
    assert report['order'] == [11, 12]
    assert report['rows'][0]['decided_by'] == 'previous_order'
    assert report['rows'][0]['score'] == report['rows'][1]['score']


def test_traces_match_actual_rounding_stability_startup_audio_and_loop(batch):
    saved = _sample(batch)
    rules = deepcopy(saved['profile'])
    rules['scoring_weights'].update(audio_codecs={'aac': 0.5}, use_startup_time=True, startup_target_ms=1000,
                                    use_playback_stability=True, playback_stability_weight=0.2, loop_penalty=-0.2)
    rules['stream_checking']['loop_check_enabled'] = True
    for row in saved['samples']:
        row.update(stability=0.5, startup_time_ms=2000, audio_stream_present=True, loop_detected=True)
    decision = next(r for r in replay(saved, rules)['rows'] if r['stream_id'] == 12)
    trace = decision['trace']
    assert trace['contributions']['audio'] == 0.5
    assert trace['total'] > 1
    assert trace['playback_deduction'] == pytest.approx(trace['total'] * 0.1)
    assert trace['startup_deduction'] == pytest.approx(trace['total'] * 0.9 * 0.125)
    assert trace['loop_deduction'] == 0.2
    assert decision['score'] == round(round(trace['total'] * 0.9 * 0.875, 2) - 0.2, 2)


def test_scoped_basic_override_and_missing_detector_do_not_invent_rank(batch):
    saved = _sample(batch)
    rules = deepcopy(saved['profile'])
    rules['stream_checking']['blank_check_enabled'] = True
    rules['provider_rules'] = {'2': {'mode': 'basic'}}
    result = replay(saved, rules)
    assert result['order'] is None
    by_id = {row['stream_id']: row for row in result['rows']}
    assert by_id[11]['provider_mode'] == 'basic' and not by_id[11]['missing']
    assert by_id[12]['missing'] == ['missing_blank']
    assert all('decided_by' not in row for row in result['rows'])


def test_inputs_are_allowlisted_at_checkpoint_boundary(batch):
    saved = _sample(batch)
    row = saved['samples'][0]
    row.update(name='secret', stream_url='https://secret', error='secret', video_codec='secret',
               score_breakdown={'url': 'secret'}, dead_reason='secret')
    saved['profile'].update(run_actions={'before': ['secret']})
    saved['profile']['scoring_weights'].update(_playback_stability={'1': 'secret'})
    assert 'secret' not in json.dumps(project({'score_inputs': saved}))


@pytest.mark.integration
def test_real_automation_report_after_pause_replays_scores_and_original_tie_order(period_run, monkeypatch):
    manager = period_run.manager
    period_run.add_period('Full', (1, 2), limit=10, due=True)
    record = manager.full_check.record

    def pause(*args, **kwargs):
        record(*args, **kwargs)
        assert manager.maintenance_action('pause', manager.get_run_status()['run_id'])

    monkeypatch.setattr(manager.full_check, 'record', pause)
    manager.run_automation_cycle()
    state = manager.get_run_status()
    assert state['state'] == 'paused'
    manager.full_check = FullCheck()
    assert manager.full_check.claim(state['run_id'])
    manager._run_claimed_cycle(False, None, manager.full_check.checkpoint)
    report = manager.changelog.add_automation_run_entry.call_args.args[0]
    with connection.get_session() as db, db.begin():
        db.add(Run(id=44, raw_details=json.dumps(report, default=str)))
    response = _post(channel_ids=[1, 2], run_id=44).get_json()['channels']
    for channel in response:
        assert channel['source'] == 'run'
        cid = channel['channel_id']
        assert channel['before']['order'] == channel['recorded_order'] == period_run.channels[cid]['streams']
        assert len(channel['before']['rows']) == 12
        assert channel['before']['rows'][0]['decided_by'] == 'previous_order'
        assert channel['before']['rows'][-1]['decided_by'] == 'profile_limit'


def test_silence_history_is_never_transferred_to_a_different_profile(batch):
    saved = _sample(batch)
    saved['profile']['stream_checking'].update(silent_audio_check_enabled=True, silent_audio_action='demote')
    rules = deepcopy(saved['profile'])
    rules['id'] = 99
    for sample in saved['samples']:
        sample.update(silent_audio_probe_ran=True, silent_audio_detected=True, silent_audio_confirmed=True)
    outcome = replay(saved, rules)
    assert outcome['order'] is None
    assert all('unverified_silence_history' in row['missing'] for row in outcome['rows'])


def test_corrupt_saved_order_cannot_be_explained_as_a_replay(batch):
    saved = _sample(batch)
    saved['order'].reverse()
    replayed = replay(saved, saved['profile'])
    assert replayed['status'] == 'mismatch' and replayed['order'] is None
    assert not any('decided_by' in row for row in replayed['rows'])


def _record(saved):
    stats = {'checked_streams': [{'stream_id': 11, 'status': 'completed', 'stream_name': 'First'},
                                 {'stream_id': 12, 'status': 'completed', 'stream_name': 'Second'}]}
    if saved:
        stats.update(score_inputs=saved)
    channel = {'channel_id': 1, 'channel_name': 'Test Channel',
               'steps': [{'step': 'Quality Check', 'details': stats}]}
    with connection.get_session() as db, db.begin():
        db.add(Run(id=8, run_type='automation_run', raw_details=json.dumps({'periods': [{'channels': [channel]}]})))
        if saved:
            db.add(AutomationProfile(id=8, name='Test', extra_settings=saved['profile']))


def _post(**payload):
    with Flask(__name__).app_context():
        return score_preview_response(payload)


def test_corrupt_indexed_report_does_not_break_other_channels_or_replace_a_pinned_run():
    _record(None)
    with connection.get_session() as db, db.begin():
        db.add(Run(id=9, run_type='automation_run', raw_details='{'))
        db.flush()
        db.add_all([ChannelHealth(channel_id=cid, run_id=rid) for cid, rid in [(1, 8), (1, 9), (2, 9)]])
    results = _post(channel_ids=[1, 2]).get_json()['channels']
    assert results[0]['run_id'] == 8 and results[1]['source'] == 'unavailable'
    pinned = _post(channel_ids=[1], run_id=9).get_json()['channels'][0]
    assert pinned['source'] == 'unavailable' and 'run_id' not in pinned


def test_score_names_do_not_return_bearer_or_query_credentials():
    with connection.get_session() as db, db.begin():
        db.add_all([Channel(id=i, name=n) for i, n in enumerate(
            ('Bearer private', 'token=private', 'private?signature', 'Normal'), 1)])
    with Flask(__name__).app_context():
        labels = score_channels_response().get_json()['channels']
    assert {row['id']: row['name'] for row in labels} == {1: None, 2: None, 3: None, 4: 'Normal'}


def test_handler_replays_only_named_run_and_makes_no_writes(batch, clean_test_db):
    saved = _sample(batch)
    _record(saved)
    writes = []

    @event.listens_for(clean_test_db, 'before_cursor_execute')
    def observe(conn, cursor, statement, params, context, many):
        if not statement.lstrip().upper().startswith('SELECT'):
            writes.append(statement)

    draft = {key: deepcopy(saved['profile'][key]) for key in ('stream_checking', 'scoring_weights')}
    draft['stream_checking'].update(m3u_priority_mode='absolute', m3u_priority=[2])
    result = _post(channel_ids=[1, 2], run_id=8, profile_id='8', draft=draft).get_json()['channels']
    assert result[0]['before']['order'] == [12, 11]
    assert result[0]['after']['order'] == [11, 12]
    assert result[1]['source'] == 'unavailable'
    assert _post(channel_ids=[1], run_id=7).get_json()['channels'][0]['source'] == 'unavailable'
    assert not writes
    assert len(batch.calls) == 2 and len(batch.writes) == 1


def test_preview_uses_in_memory_inventory_without_initialization_or_sql_mirror():
    udi = object.__new__(UDIManager)
    udi._lock = RLock()
    udi._initialized = True
    udi._ensure_initialized = Mock(side_effect=AssertionError('preview must not initialize UDI'))
    udi._channels_by_id = {42: {'name': 'In memory', 'streams': [101, 102]}}
    udi._streams_by_id = {101: {
        'name': 'First', 'url': 'https://secret.invalid', 'm3u_account_id': 7,
        'stream_stats_updated_at': '2026-03-04T10:11:12Z',
        'stream_stats': {'ffmpeg_output_bitrate': 5500, 'resolution': '1280x720', 'source_fps': 50},
    }}
    draft = {'stream_checking': {'enabled': True}}
    before = deepcopy(udi._streams_by_id)
    with Flask(__name__).app_context():
        assert score_channels_response(udi).get_json()['channels'] == [{'id': 42, 'name': 'In memory'}]
        result = score_preview_response({'channel_ids': [42], 'draft': draft}, udi).get_json()['channels'][0]
        pinned = score_preview_response({'channel_ids': [42], 'draft': draft, 'run_id': 9}, udi)
    assert pinned.get_json()['channels'][0]['source'] == 'unavailable'
    assert result['source'] == 'inventory' and result['name'] == 'In memory'
    assert result['streams'][0]['account_id'] == 7
    assert result['streams'][0]['measured_at'] == '2026-03-04T10:11:12+00:00'
    assert result['streams'][1]['sample'] is None
    assert result['after']['order'] is None
    assert 'secret' not in json.dumps(result)
    assert udi._streams_by_id == before
    udi._ensure_initialized.assert_not_called()


def test_legacy_and_inventory_fallback_never_mix_and_ties_are_unranked():
    _record(None)
    stats = {'ffmpeg_output_bitrate': 5500, 'resolution': '1280x720', 'source_fps': 50, 'video_codec': 'h264'}
    with connection.get_session() as db, db.begin():
        db.add(Channel(id=1, name='Local', streams=[
            Stream(id=sid, name=f'Local {sid}', url='https://secret.invalid', stream_stats=stats)
            for sid in (21, 22)
        ]))
    with Flask(__name__).app_context():
        assert score_channels_response().get_json()['channels'] == [{'id': 1, 'name': 'Local'}]
    draft = {'stream_checking': {'enabled': True}, 'scoring_weights': {'fps': 0.3}}
    historical = _post(channel_ids=[1], run_id=8, draft=draft).get_json()['channels'][0]
    assert historical['source'] == 'legacy'
    assert 'after' not in historical
    current = _post(channel_ids=[1], draft=draft).get_json()['channels'][0]
    assert current['source'] == 'inventory'
    assert sorted(row['stream_id'] for row in current['streams']) == [21, 22]
    assert current['after']['order'] is None and 'run_id' not in current
    assert 'secret' not in json.dumps(current)


@pytest.mark.parametrize('payload', [
    {'channel_ids': [True]}, {'channel_ids': [0]}, {'channel_ids': [1] * 21},
    {'channel_ids': [1], 'draft': {'stream_checking': {'min_bitrate': []}}},
    {'channel_ids': [1], 'draft': {'run_actions': {}}}, {'channel_ids': [1], 'source': 'https://secret.invalid'},
])
def test_reject_invalid_or_out_of_scope_input(payload):
    assert _post(**payload)[1] == 400
