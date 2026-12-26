"""Only cached, local channel data and in-memory telemetry."""
import json
from unittest.mock import Mock

from flask import Flask
import pytest

from apps.database.connection import get_session
from apps.database.models import ChannelHealth, ChannelRegexConfig, ChannelRegexPattern, Run
from apps.telemetry.channel_details import channel_details_response, HISTORY_LIMIT
from apps.telemetry.check_results import check_results


@pytest.fixture
def details():
    udi, config = Mock(), Mock()
    udi.get_channel_by_id.return_value = dict(id=14, name='Sports', streams=[82, 81], group_id=11)
    udi.get_stream_by_id.side_effect = lambda sid: dict(
        id=sid, name=f'Input {sid}', m3u_account={'id': '6'}, url='https://private.invalid/key')
    config.get_effective_configuration.return_value = dict(
        profile={'id': '3', 'name': 'Standard'}, period_id=1, period_name='Weekday')
    config.get_effective_epg_scheduled_profile.return_value = {'name': 'Schedule'}
    config.get_channel_periods.return_value = {'1': '3'}
    with Flask(__name__).app_context():
        def get(channel=14, **args):
            response = channel_details_response(channel, args, lambda: udi, lambda: config)
            if isinstance(response, tuple):
                return response[1], response[0].json
            assert response.headers['Cache-Control'] == 'no-store'
            return response.status_code, response.json
        yield get, udi


def add_run(cid=14, kind='automation_run', bad=False):
    sample = dict(stream_id=81, status='completed', m3u_account_id='6', stream_name='Source 81',
                  resolution='1920x1080', url='https://private.invalid/key', silent_audio_detected=True)
    skipped = dict(stream_id=82, status='skipped', skip_reason='grace_period', name='token=private')
    channel = dict(channel_id=cid, channel_name='Archive', profile_id='7', profile_name='Old',
                   steps=[dict(step='Assignment', status='success', details={'added_count': 1, 'streams': [sample]}),
                          dict(step='Quality Check', status='success', details={
                              'checked_streams': [sample], 'skipped_streams': [skipped], 'error': 'private',
                              'score_inputs': {'order': [82, 81]}})])
    with get_session() as db:
        report = Run(run_type=kind, raw_details='{' if bad else json.dumps(
            {'periods': [{'period_id': 9, 'channels': [channel, dict(channel, channel_id=21)]}]}),
            raw_subentries=json.dumps([{'group': 'check', 'items': [
                dict(channel_id=cid, stats={'stream_details': [sample]})]}]))
        db.add(report)
        db.flush()
        db.add(ChannelHealth(channel_id=cid, run_id=report.id))
        db.commit()
        return report.id


def test_pinned_channel_distinguishes_current_order_and_reports(details):
    get, udi = details
    with get_session() as db:
        db.add(ChannelRegexConfig(channel_id='14', patterns=[
            ChannelRegexPattern(pattern='^Test$', m3u_accounts=[6], step_order=3)]))
        db.commit()
    first = add_run()
    for _ in range(HISTORY_LIMIT + 1):
        add_run()
    status, data = get(run_id=str(first))
    assert status == 200 and data['more'] and data['selected'] == first
    assert len(data['history']) == HISTORY_LIMIT + 1
    assert 'private' not in json.dumps(data)
    assert data['current']['profile'] == 'Standard' and data['current']['epg'] == 'Schedule'
    assert data['current']['source'] == 'channel'
    assert [s['id'] for s in data['current']['streams']] == [82, 81]
    assert data['matching']['rules'] == [dict(pattern='^Test$', providers=[6], priority=3)]
    report = data['history'][-1]
    assert report['events'][0]['stream_ids'] == [81] and report['events'][1]['error']
    row, skipped = report['results']
    assert row['profile'] == 'Old' and row['rank'] == 2 and row['provider_id'] == 6
    assert not skipped['measured']
    with get_session() as db:
        expected = check_results(db.get(Run, first), 'silence')
    assert [r['stream_id'] for r in report['results'] if 'silence' in r['outcomes']] == [
        item['stream_id'] for item in expected['items'] if item['channel_id'] == 14]
    udi.get_channel_by_id.assert_called_once_with(14, fetch_if_missing=False)


@pytest.mark.parametrize('kind', ['batch_stream_check', 'single_channel_check'])
def test_deleted_channel_manual_report_never_falls_back(details, kind):
    get, udi = details
    udi.get_channel_by_id.return_value = None
    own, other = add_run(kind=kind), add_run(cid=99)
    status, data = get(run_id=own)
    assert status == 200 and not data['current']
    assert data['history'][0]['results'][0]['rank_source'] == 'report'
    assert get(run_id=other)[0] == 404
    assert get(run_id=9999999)[0] == 404
    assert get(channel=45)[0] == 404
    for invalid in (0, -3, 10**30, 'foreign'):
        assert get(run_id=invalid)[0] == 400
    assert get(channel=2**63)[0] == 400


def test_partial_history_and_missing_cache(details):
    get, udi = details
    udi.is_initialized.return_value = False
    valid = add_run()
    broken = add_run(bad=True)
    status, data = get()
    assert status == 200 and data['unreadable'] == [broken] and data['selected'] == valid
    assert get(run_id=broken)[0] == 404
    udi.get_channel_by_id.assert_not_called()
