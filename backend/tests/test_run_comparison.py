"""Real in-memory SQL, no calls to the current inventory, streams or external services."""
from datetime import datetime, timedelta, timezone
import json

import pytest
from flask import Flask

from apps.database import connection
from apps.database.models import ChannelHealth, Run
from apps.telemetry.check_results import CATEGORIES, PROBES, check_results, provider_id
from apps.telemetry.run_comparison import (
    compare_runs, find_baseline, get_run_comparison_response, latest_channel_groups, measured_assignments,
)


@pytest.fixture
def db():
    with Flask(__name__).app_context(), connection.get_session() as session:
        yield session


def stream(sid, status='completed', **extra):
    return {'stream_id': sid, 'stream_name': f'Source {sid}', 'status': status, **extra}


def group(cid, *rows, profile=1, skipped=None, inputs=None):
    stats = {'checked_streams': rows, 'skipped_streams': skipped or [], 'score_inputs': inputs}
    return {'channel_id': cid, 'channel_name': f'Channel {cid}', 'profile_id': str(profile),
            'profile_name': f'Profile {profile}', 'steps': [{'step': 'Quality Check', 'details': stats}]}


def save(db, *channels, period=1, age=0, outcome='completed', kind='automation_run', index=False):
    details = {'periods': [{'period_id': period, 'channels': channels}]}
    items = []
    for channel in channels:
        stats = channel['steps'][0]['details']
        items.append({**channel, 'stats': {**stats, 'stream_details': stats['checked_streams']}})
    time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=age)
    run = Run(timestamp=time, run_type=kind, raw_details=json.dumps(details),
              raw_subentries=json.dumps([{'group': 'check', 'items': items}]), job_outcome=outcome)
    db.add(run)
    db.flush()
    if index:
        for channel in channels:
            db.add(ChannelHealth(channel_id=channel['channel_id'], run_id=run.id))
    db.commit()
    return run


def request(**args):
    response = get_run_comparison_response(request_args=args)
    assert not isinstance(response, tuple), response[0].get_json()
    assert response.headers['Cache-Control'] == 'no-store'
    return response.get_json()


def test_reference_selection_uses_completed_full_checks_and_stable_period_scope(db):
    good = group(1, stream(3))
    older = save(db, good)
    expected = save(db, good)
    save(db, good, outcome='aborted')
    save(db, good, outcome='completed_degraded')
    save(db, good, kind='batch_stream_check')
    save(db, good, period=99)
    save(db, group(7, stream(3)))
    save(db, group(1, stream(3, from_cache=True)))
    current = save(db, good)
    assert find_baseline(db, current).id == expected.id
    assert request()['baseline']['id'] == expected.id
    assert request(run_id=current.id, baseline_id=older.id)['baseline']['id'] == older.id
    assert request(scope='range')['run_count'] == 8


def test_legacy_failed_outcome_and_unmeasured_runs_are_never_default_choices(db):
    eligible = save(db, group(1, stream(3)))
    broken = save(db, group(1, stream(3, 'dead')), outcome=None)
    broken.raw_details = json.dumps({**json.loads(broken.raw_details), 'job_outcome': 'failed'})
    db.commit()
    save(db, group(1, stream(3, 'cached')))
    assert request()['run']['id'] == eligible.id
    latest = save(db, group(1, stream(3)))
    assert request(run_id=latest.id)['baseline']['id'] == eligible.id
    assert request(run_id=broken.id)['baseline'] is None


def test_new_existing_recovered_and_last_source_loss_are_distinct_assignments(db):
    old = save(db, group(1, stream(10), stream(11, 'dead')), group(2, stream(10, 'dead'), stream(12)))
    now = save(db, group(1, stream(10, 'dead'), stream(11, 'failed')), group(2, stream(10), stream(12)))
    pairs = compare_runs(now, old)
    assert [r['change'] for r in pairs] == ['new', 'ongoing', 'recovered', 'unchanged']
    assert [r['channel_id'] for r in pairs if r['last_working_lost']] == [1]
    result = request(run_id=now.id, change='last_working_lost')
    assert result['counts']['last_working_lost'] == result['matches'] == 1
    assert result['items'][0]['stream_id'] == 10
    assert request(run_id=now.id, change='recovered', channel_id=2)['matches'] == 1


def test_issue_totals_and_filtering_before_pagination_match_dashboard_even_after_newer_run(db):
    before = [stream(sid, 'dead' if sid <= 140 else 'completed') for sid in range(1, 166)]
    save(db, group(5, *before))
    selected = save(db, group(5, *(stream(sid, 'failed') for sid in range(1, 166))))
    save(db, group(5, stream(1)))
    data = request(run_id=selected.id, category='failed', page=4)
    assert data['matches'] == check_results(selected, 'failed')['matches'] == 165
    assert data['counts']['new'] == 25 and data['counts']['ongoing'] == 140
    assert [row['stream_id'] for row in data['items']] == list(range(151, 166))
    assert request(run_id=selected.id, change='new')['matches'] == 25


@pytest.mark.parametrize('kind', ['automation_run', 'single_channel_check', 'batch_stream_check'])
def test_all_drilldown_predicates_use_the_dashboard_denominator(db, kind):
    save(db, group(5, stream(1), stream(100)))
    run = save(db, group(5, stream(1, 'blank', freeze_detected=True), stream(2, from_cache=True),
                         stream(3, silent_audio_detected=True), stream(4, 'dead'),
                         skipped=[{'id': 2}, {'id': 5}]), kind=kind)
    for category in (*CATEGORIES, *('unchecked_' + p for p in PROBES)):
        expected = check_results(run, category)
        data = request(run_id=run.id, category=category)
        assert data['matches'] == expected['matches']
        assert [item['stream_id'] for item in data['items']] == [item['stream_id'] for item in expected['items']]
        if kind != 'automation_run':
            assert not data['baseline'] and data['counts']['new'] == 0


def test_missing_skipped_and_untested_detectors_never_fake_recovery_or_loss(db):
    old = save(db, group(5, stream(1), stream(2, 'dead'), stream(3), stream(4, 'blank'),
                         stream(5, 'dead'), stream(6, silent_audio_detected=False)))
    run = save(db, group(5, stream(1, 'dead'), stream(2, from_cache=True), stream(3, silent_audio_detected=True),
                         stream(4), stream(6, silent_audio_detected=True), stream(7, 'failed')))
    pairs = compare_runs(run, old)
    assert {r['stream_id']: r['change'] for r in pairs} == {
        1: 'new', 2: 'missing', 3: 'missing', 4: 'missing', 5: 'missing', 6: 'new', 7: 'missing',
    }
    assert not any(r['last_working_lost'] for r in pairs)
    assert request(run_id=run.id, category='unchecked')['matches'] == 1
    assert request(run_id=run.id, change='missing')['matches'] == 5
    assert request(run_id=run.id, change='missing', category='failed')['matches'] == 1


def test_top_uses_saved_order_not_score_and_profile_changes_are_not_new_failures(db):
    old = save(db, group(1, stream(1, score=1), stream(2, score=8), inputs={'order': [1, 2]}),
               group(2, stream(3)), group(3, stream(4), inputs={'profile': {'stream_checking': {'limit': 1}}}))
    now = save(db, group(1, stream(1, score=1), stream(2, score=8), inputs={'order': [2, 1]}),
               group(2, stream(3, 'dead'), profile=3),
               group(3, stream(4, 'dead'), inputs={'profile': {'stream_checking': {'limit': 2}}}))
    pairs = compare_runs(now, old)
    assert [row['stream_id'] for row in pairs if row['top_changed']] == [2]
    assert [row['change'] for row in pairs] == ['unchanged', 'unchanged', 'profile_changed', 'profile_changed']
    assert request(run_id=now.id, profile_id=3, change='profile_changed')['matches'] == 1
    assert request(run_id=now.id, change='top_changed')['items'][0]['previous_top_id'] == 1
    assert not any(r['last_working_lost'] for r in pairs)


def test_provider_identity_is_numeric_only_and_response_does_not_serialize_raw_fields(db):
    assert provider_id({'m3u_account': '123'}) is None
    assert provider_id({'m3u_account': True}) is None
    assert provider_id({'m3u_account': 123}) == 123
    assert provider_id({'provider_check': {'account_id': '42'}, 'm3u_account_id': 3}) == 42
    save(db, group(2, stream(3, m3u_account_id=9), stream(4, m3u_account_id=3)))
    now = save(db, group(2, stream(3, 'dead', m3u_account_id=7, stream_name='token=secret',
                                   quality_reason='supersecret', timestamp='private', url='https://secret'),
                         stream(4, 'dead', m3u_account='https://secret', provider_check={'account_id': 3},
                                checked_at='2026-01-02T03:04:05', quality_reason_detail='missing_bitrate')))
    data = request(run_id=now.id, provider_id=7)
    assert data['matches'] == data['counts']['missing'] == 1
    assert 'secret' not in json.dumps(data)
    row = list(measured_assignments(now))[1]
    assert row['timestamp'] == '2026-01-02T03:04:05+00:00' and row['reason'] == 'missing_bitrate'
    assert request(run_id=now.id, provider_id=3, change='new')['matches'] == 1


def test_range_uses_distinct_predecessors_and_respects_dates(db):
    save(db, group(2, stream(1)), age=48)
    first = save(db, group(2, stream(1, 'dead')), age=12)
    last = save(db, group(2, stream(1)), age=1)
    result = request(scope='range', days=1, channel_id=2)
    assert result['run_count'] == result['compared'] == 2
    assert [(r['run_id'], r['change']) for r in result['items']] == [(last.id, 'recovered'), (first.id, 'new')]
    day = first.timestamp.date().isoformat()
    exact = request(scope='range', **{'from': day, 'to': day})
    assert exact['run_count'] == 1 + (last.timestamp.date() == first.timestamp.date())


def test_latest_group_uses_channel_index_and_explicit_run_never_falls_back(db):
    old = save(db, group(5, stream(2)), index=True)
    latest = save(db, group(5, stream(2, from_cache=True)), group(3, stream(7)), index=True)
    groups = latest_channel_groups(db, [5, 3, 10])
    assert groups[5][0].id == old.id and groups[3][0].id == latest.id and 10 not in groups
    assert latest_channel_groups(db, [5], latest.id)[5][0].id == latest.id
    assert not latest_channel_groups(db, [5], latest.id + 1)


def test_bad_input_and_incompatible_baseline_return_clear_errors(db):
    old = save(db, group(1, stream(1)), period=2)
    current = save(db, group(1, stream(1)))
    for args in ({'page': 0}, {'run_id': True}, {'days': 999}, {'change': 'invalid'}, {'category': 'other'},
                 {'provider_id': -1}, {'scope': 'range', 'run_id': 1}, {'from': 'bad'}):
        assert get_run_comparison_response(request_args=args)[1] == 400
    assert get_run_comparison_response(request_args={'run_id': 999})[1] == 404
    for target, earlier in ((current.id, old.id), (old.id, current.id)):
        assert get_run_comparison_response(request_args={'run_id': target, 'baseline_id': earlier})[1] == 409


@pytest.mark.parametrize('kind,expected', [
    ('InvalidComparison', 400), ('InvalidWindow', 400), ('MissingCheck', 404), ('InvalidBaseline', 409),
])
def test_comparison_responses_never_forward_exception_details(db, monkeypatch, kind, expected):
    from apps.telemetry import comparison_api

    def fail(*args):
        raise getattr(comparison_api, kind)('private exception details')

    monkeypatch.setattr(comparison_api, '_results', fail)
    response, status = get_run_comparison_response(request_args={})
    assert status == expected
    assert response.get_json()['error']
    assert 'private exception details' not in response.get_data(as_text=True)
