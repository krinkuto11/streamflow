"""Reliability on the real ranking path with detached probes and local evidence."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from threading import RLock
from unittest.mock import Mock

from flask import Flask
import pytest
from sqlalchemy import event

from apps.api.score_preview_handlers import score_preview_response
from apps.automation.full_check import project
from apps.database import connection
from apps.database.models import ChannelHealth, Run
from apps.stream.checker import reliability_history as history
from apps.stream.checker.reliability import adjust_scores, assess, measurement
from apps.stream.checker.reliability_config import reliability_options
from apps.stream.checker.score_inputs import project_sample
from apps.stream.checker.score_replay import replay
from apps.stream.playback_stability_service import PlaybackStabilityService, source_fingerprint
from apps.udi.manager import UDIManager
from backend.tests.test_full_check_overlap import batch  # noqa: F401


ENABLED = dict(reliability_enabled=True, reliability_weight=0.25, reliability_min_checks=5)


def _sample(sid, **extra):
    return dict({'stream_id': sid, 'failed_quality_check': False, 'score': 0.8, 'fps': 50,
                 'video_codec': 'h264', 'resolution': '1920x1080', 'bitrate_kbps': 5000}, **extra)


def _recorded_group(*, pid=1, name='Feed 12', control=True, **extra):
    sample = _sample(12, **{'failed_quality_check': True, 'quality_reason_detail': 'fps_below_threshold', **extra})
    data = {'version': 1, 'sources': [[12, pid], [11, pid]], 'samples': [sample]}
    if control:
        data['samples'].append(_sample(11))
    return {'score_inputs': data, 'checked_streams': [{'stream_id': 12, 'stream_name': name, 'status': 'low_quality'}]}


def _report(db, *, age=1, details=None, duplicate=False, **extra):
    group = details or _recorded_group(**extra)
    step = {'step': 'Quality Check', 'details': group}
    channel = {'channel_id': 1, 'steps': [step, step] if duplicate else [step]}
    run = Run(timestamp=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=age),
              raw_details=json.dumps({'periods': [{'channels': [channel]}]}), job_outcome='completed')
    db.add(run)
    return run


def _seed(n=5):
    with connection.get_session() as db, db.begin():
        for i in range(n):
            _report(db, age=i + 1, duplicate=True)


def _evidence():
    return history.ReliabilityWindow().evidence(1, {12: (1, 'Feed 12', None)}, separate=True)[12]


@pytest.mark.parametrize('bad', [
    {'reliability_enabled': 1}, {'reliability_weight': -0.01}, {'reliability_weight': 0.26},
    {'reliability_weight': float('nan')}, {'reliability_min_checks': 4}, {'reliability_min_checks': 31},
    {'reliability_min_checks': True}, {'reliability_min_checks': 5.2},
])
def test_invalid_profile_cannot_change_scores(bad):
    with pytest.raises(ValueError):
        reliability_options(bad, strict=True)
    assert not reliability_options({**ENABLED, **bad})['reliability_enabled']
    inactive = dict(ENABLED, reliability_enabled=False)
    assert reliability_options(inactive, strict=True) == inactive


def test_default_does_not_read_history_or_change_ranks_and_opt_in_queries_once(batch, clean_test_db):
    _seed()
    reads = []

    @event.listens_for(clean_test_db, 'before_cursor_execute')
    def observe(conn, cursor, statement, params, context, many):
        if 'FROM runs' in statement:
            reads.append(statement)

    original = batch.run()[1]
    assert original['score_inputs']['order'] == [12, 11] and not reads
    assert 'reliability_enabled' not in original['score_inputs']['profile']['stream_checking']
    batch.profile['stream_checking'].update(ENABLED)
    outcome = batch.run()[1]
    saved = outcome['score_inputs']
    assert saved['order'] == [11, 12]
    assert len(reads) == 1
    assert len(batch.calls) == 8
    assert history.batch_window.get() is None
    assert project({'score_inputs': saved}) == {'score_inputs': saved}
    assert 'invalid' not in json.dumps(saved)
    with connection.get_session() as db, db.begin():
        db.query(Run).delete()
    restored = replay(saved, saved['profile'])
    assert restored['status'] == 'ok' and restored['order'] == [11, 12]
    row = restored['rows'][1]
    assert row['stream_id'] == 12 and row['reliability']['checks'] == row['reliability']['issues'] == 5
    assert row['reliability']['weight'] == 0.25
    assert row['reliability']['deduction'] > 0


def test_skips_outages_partial_old_reports_and_event_placeholders_never_count():
    with connection.get_session() as db, db.begin():
        _report(db, age=8 * 1440)
        _report(db, control=False)
        _report(db, status='timeout')
        _report(db).job_outcome = 'completed_degraded'
        _report(db, cached=True)
        _report(db, measurement_incomplete=True)
        _report(db, provider_limit_skipped=True)
        _report(db, blank_detected=True)
        _report(db).job_category = 'event_check'
        _report(db, duplicate=True)
    evidence = _evidence()
    assert evidence['checks'] == evidence['issues'] == 1
    assert evidence['outages'] == 3 and evidence['events'] == 2 and evidence['unchecked'] == 3
    assert assess(_sample(12), evidence, ENABLED, False)['state'] == 'insufficient'


def test_disabled_visual_probe_preserves_fresh_and_recorded_measurements():
    flags = dict(visual_probe_ran=False, visual_probe_completed=False, measurement_incomplete=False)
    complete = _sample(12, status='OK', **flags)
    with connection.get_session() as db, db.begin():
        for age in range(1, 6):
            group = _recorded_group(**flags)
            samples = group['score_inputs']['samples']
            samples[1].update(flags)
            group['score_inputs']['samples'] = [project_sample(item) for item in samples]
            _report(db, age=age, details=group)
        _report(db, visual_probe_ran=True, visual_probe_completed=False)
        _report(db, visual_probe_ran=False, visual_probe_completed=False, measurement_incomplete=True)
    info = _evidence()
    assert info['checks'] == info['issues'] == 5 and info['unchecked'] == 2
    for row in (complete, project_sample(complete)):
        assert measurement(row) == 'healthy'
        assert assess(row, info, ENABLED, False)['score'] == 0.6
    for extra in ({'visual_probe_ran': True}, {'visual_probe_incomplete': True}, {'measurement_incomplete': True}):
        assert assess({**complete, **extra}, info, ENABLED, False)['state'] == 'no_measurement'
    assert measurement(_sample(12, visual_probe_completed=False)) == 'unchecked'
    assert measurement(_sample(12, visual_probe_ran=True, visual_probe_completed=True)) == 'healthy'


@pytest.mark.parametrize('change', [{'pid': 9}, {'name': 'Different source'}])
def test_reused_id_breaks_the_historical_chain_even_after_reassignment(change):
    with connection.get_session() as db, db.begin():
        _report(db, age=1, **change)
        _report(db, age=2)
    assert _evidence()['state'] == 'identity_changed'
    with connection.get_session() as db, db.begin():
        _report(db, age=0)
    assert _evidence()['checks'] == 1


def test_corrupt_history_is_neutral_even_if_other_reports_would_be_eligible():
    _seed()
    with connection.get_session() as db, db.begin():
        _report(db, age=10).raw_details = '{'
    evidence = _evidence()
    assert evidence['state'] == 'unavailable'
    assert assess(_sample(12), evidence, ENABLED, False)['deduction'] == 0


def test_window_includes_batch_measurements_and_marks_capped_coverage():
    with connection.get_session() as db, db.begin():
        for i in range(65):
            _report(db, age=i + 2)
        details = _recorded_group()
        details['stream_details'] = details.pop('checked_streams')
        details['score_inputs']['samples'] = []
        db.add(Run(run_type='batch_stream_check', raw_subentries=json.dumps([
            {'group': 'check', 'items': [{'channel_id': 1, 'stats': details}]},
        ])))
    row = _evidence()
    assert row['capped'] and row['reports'] == 64 and row['unchecked'] == 1
    assert row['checks'] == row['issues'] == 63


def test_queue_window_lives_for_one_generation_and_ties_keep_assignment_order(batch):
    checker = batch.service
    generation = checker._start_batch_changelog()
    window = checker._queue_reliability_window(generation)
    assert window is checker._queue_reliability_window(generation)
    assert checker._queue_reliability_window(generation + 1) is None
    checker._finalize_batch_changelog(batch_generation=generation)
    assert checker._reliability_window is None
    assert window is not checker._queue_reliability_window(checker._start_batch_changelog())
    batch.profile['stream_checking'].update(ENABLED)
    batch.profile['scoring_weights'] = {'bitrate': 0}
    batch.channels[1]['streams'] = [12, 11]
    saved = batch.run(ids=[1])[1]['score_inputs']
    assert saved['order'] == [12, 11]
    result = replay(saved, saved['profile'])
    assert result['rows'][0]['decided_by'] == 'previous_order'
    assert result['rows'][0]['reliability']['state'] == 'insufficient'


def test_playback_is_url_bound_and_requires_real_observation_thresholds(monkeypatch):
    _seed()
    stream = {'id': 12, 'name': 'Feed 12', 'm3u_account_id': 1, 'url': 'https://secret.invalid'}
    row = {'source_fingerprint': source_fingerprint(stream), 'stream_id': 12, 'observed_seconds': 600,
           'samples': 60, 'score': 0.8, 'eligible': True}
    service = PlaybackStabilityService(
        db=Mock(get_system_setting=Mock(return_value={'enabled': True})),
        repository=Mock(summaries=Mock(return_value=[row])), clock=lambda: 1234567,
    )
    service._ready = True
    service._last_success = service.clock()
    monkeypatch.setattr(history, 'get_playback_stability_service', lambda: service)
    info = history.live_evidence(1, [stream], 'automation_quality_check', False, None)[12]
    assert info['playback_score'] == 0.8 and 'secret' not in json.dumps(info)
    assert assess(_sample(12), info, ENABLED, False)['score'] == 0.68
    for modified in ({'playback_samples': 59}, {'playback_seconds': 599}, {'checks': 4, 'issues': 4}):
        assert not assess(_sample(12), {**info, **modified}, ENABLED, False)['playback_used']
    assert assess(_sample(12), info, ENABLED, True)['score'] == 0.6
    stream['url'] += '/changed'
    assert 'playback_score' not in history.live_evidence(1, [stream], 'manual', False, None)[12]
    service._last_success -= 120
    assert not service.reliability_snapshot()


def test_unmeasured_event_and_new_failure_leave_current_score_unchanged():
    evidence = {'checks': 5, 'issues': 5}
    for extra in ({'cached': True}, {'status': 'timeout'}, {'silent_audio_detected': True},
                  {'failed_quality_check': True}, {'bitrate_kbps': None}):
        assert assess(_sample(12, **extra), evidence, ENABLED, False)['deduction'] == 0
    assert measurement(_sample(12, status='OK')) == 'healthy'
    assert history.live_evidence(1, [{'id': 12}], 'teamarr_preflight', False, None)[12]['state'] == 'event'
    rows = [_sample(12), _sample(11)]
    adjust_scores(rows, ENABLED, {}, {11: evidence, 12: evidence})
    assert [row['score'] for row in rows] == [0.6, 0.6]


def test_preview_isolated_draft_uses_live_cache_without_initialization_or_writes(batch, clean_test_db):
    active = batch.run(ids=[1])[1]
    with connection.get_session() as db, db.begin():
        for i in range(5):
            _report(db, age=i + 2)
        report = _report(db, details={'score_inputs': active['score_inputs'], 'checked_streams': active['checked_streams']})
        db.flush()
        db.add(ChannelHealth(run_id=report.id, channel_id=1))
    udi = object.__new__(UDIManager)
    udi._lock, udi._initialized = RLock(), True
    udi._ensure_initialized = Mock(side_effect=AssertionError('No live access'))
    udi._channels_by_id, udi._streams_by_id = batch.channels, batch.streams
    payload = {'channel_ids': [1], 'draft': {'stream_checking': {**batch.profile['stream_checking'], **ENABLED,
                                                                'reliability_enabled': False}},
               'reliability_preview': True}
    original = deepcopy(payload)
    writes = []

    @event.listens_for(clean_test_db, 'before_cursor_execute')
    def observe(conn, cursor, statement, params, context, many):
        if not statement.lstrip().upper().startswith('SELECT'):
            writes.append(statement)

    with Flask(__name__).app_context():
        result = score_preview_response(payload, udi).get_json()['channels'][0]
        assert score_preview_response({**payload, 'run_id': 1}, udi)[1] == 400
    assert result['reliability_preview'] and result['before']['order'] == [12, 11]
    assert result['after']['order'] == [11, 12]
    assert not writes and payload == original and len(batch.calls) == 2
    assert 'https://' not in json.dumps(result)
    udi._ensure_initialized.assert_not_called()
