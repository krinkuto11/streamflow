"""Read-only score requests. Never initialize the checker, UDI or a provider."""

from datetime import timezone
import math
import re

from flask import jsonify

from apps.automation.automation_config_manager import get_automation_config_manager
from apps.core.stream_stats_utils import extract_stream_stats
from apps.database.connection import get_session
from apps.database.models import Channel, Stream, SystemSetting, channel_streams
from apps.stream.checker.bitrate import CheckerBitrateMixin
from apps.stream.checker.score_inputs import global_weights, positive_id, project_inputs, project_sample, score_profile
from apps.stream.checker.score_replay import replay
from apps.telemetry.check_results import iter_group_results, provider_id
from apps.telemetry.run_comparison import latest_channel_groups


def _label(value):
    if isinstance(value, str) and not re.search(r'://|[?&]|(?:token|pass(?:word)?|api[_-]?key)\s*=', value, re.I):
        return value[:256]
    return None


def _timestamp(value):
    if value:
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def score_channels_response():
    with get_session() as db:
        return jsonify(channels=[{'id': cid, 'name': _label(name)}
                                 for cid, name in db.query(Channel.id, Channel.name).order_by(Channel.name, Channel.id)])


def _inventory(db, cid, profile):
    """Local fallback for older runs. SQL membership has no reliable tie order."""
    data = dict(inventory=True, profile=profile, samples=[], sources=[], assigned=[], protected=[],
                custom=[], targeted=False, was_dead=[], dead=[], removed=[], order=[])
    labels = {}
    entries = db.query(
        Stream.id, Stream.name, Stream.m3u_account_id, Stream.stream_stats, Stream.stats_updated_at, Stream.is_stale,
    ).join(channel_streams, channel_streams.c.stream_id == Stream.id).filter(channel_streams.c.channel_id == cid)
    for sid, name, pid, raw, updated, stale in entries:
        labels[sid] = {'name': _label(name), 'measured_at': _timestamp(updated)}
        data['assigned'].append(sid)
        data['sources'].append([sid, pid])
        stats = CheckerBitrateMixin._load_stream_stats_blob({'stream_stats': raw})
        if stale or not stats:
            continue
        metrics = extract_stream_stats({'stream_stats': stats})
        sample = project_sample({**stats, **metrics, 'stream_id': sid, 'cached': True})
        if sample.get('measurement_incomplete') or sample.get('bitrate_preserved_from_previous_measurement'):
            sample.pop('bitrate_kbps', None)
        data['samples'].append(sample)
    return data, labels


def _legacy_rows(stats, key):
    rows = {}
    for row, sid, tags, _ in iter_group_results(stats, key):
        try:
            sid = positive_id(sid)
        except ValueError:
            continue
        raw = row.get('score_breakdown')
        terms = raw.get('contributions') if isinstance(raw, dict) else None
        rows[sid] = {
            'name': _label(row.get('name') or row.get('stream_name')), 'stream_id': sid,
            'account_id': provider_id(row), 'sample': project_sample({**row, **extract_stream_stats(row)}),
            'outcomes': tags,
            'contributions': {
                k: v for k, v in (terms.items() if isinstance(terms, dict) else [])
                if k in ('bitrate', 'resolution', 'fps', 'codec', 'hdr', 'audio')
                and type(v) in (float, int) and math.isfinite(v)
            },
        }
    return rows


def _channel(db, cid, group, saved, draft, pinned):
    result = {'channel_id': cid, 'source': 'unavailable', 'streams': []}
    data, labels = None, {}
    if group:
        run, channel, stats, key = group
        result.update(run_id=run.id, timestamp=_timestamp(run.timestamp), name=_label(channel.get('channel_name')))
        labels = _legacy_rows(stats, key)
        data = project_inputs(stats.get('score_inputs'))
        if data:
            result.update(source='run', recorded_order=data['order'])
        else:
            result.update(source='legacy', streams=list(labels.values()))
    if not data and draft and not pinned:
        # Never combine local measurements with a historical assignment or profile.
        data, labels = _inventory(db, cid, saved or draft)
        if not data['assigned']:
            return result
        result = {'channel_id': cid, 'source': 'inventory',
                  'name': _label(db.query(Channel.name).filter_by(id=cid).scalar())}
    if not data:
        return result
    accounts, samples = dict(data['sources']), {row['stream_id']: row for row in data['samples']}
    result['streams'] = [{
        **labels.get(sid, {}), 'stream_id': sid, 'sample': samples.get(sid),
        'account_id': accounts.get(sid), 'protected': sid in data['protected'], 'custom': sid in data['custom'],
    } for sid in dict.fromkeys([*data['assigned'], *accounts, *data['custom'], *labels])]
    if saved or not data.get('inventory'):
        result['before'] = replay(data, saved or data['profile'])
    if draft:
        result['after'] = replay(data, draft)
    return result


def _profile(profile):
    if profile.get('scoring_weights') is None:
        # Constructing StreamCheckConfig here could trigger a config migration.
        with get_session() as db:
            setting = db.get(SystemSetting, 'stream_checker_config')
            scoring = (setting.value or {}).get('scoring', {}) if setting else {}
        profile = {**profile, 'scoring_weights': global_weights(scoring)}
    return score_profile(profile)


def score_preview_response(payload):
    try:
        if (not isinstance(payload, dict) or set(payload) - {'channel_ids', 'run_id', 'profile_id', 'draft'}
                or not isinstance(payload.get('channel_ids'), list) or not 1 <= len(payload['channel_ids']) <= 20):
            raise ValueError()
        ids = list(dict.fromkeys(positive_id(cid) for cid in payload['channel_ids']))
        run_id = positive_id(payload['run_id']) if 'run_id' in payload else None
        saved = draft = pid = None
        if 'profile_id' in payload:
            pid = positive_id(payload['profile_id'])
            profile = get_automation_config_manager().get_profile(str(pid))
            if not profile:
                return jsonify(error='Profile not found.'), 404
            saved = _profile(profile)
        if 'draft' in payload:
            item = payload['draft']
            if not isinstance(item, dict) or set(item) - {'stream_checking', 'scoring_weights'}:
                raise ValueError()
            draft = _profile({**item, 'id': pid})
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
        return jsonify(error='Select up to 20 channels and check the profile values.'), 400
    with get_session() as db:
        groups = latest_channel_groups(db, ids, run_id=run_id)
        channels = []
        for cid in ids:
            try:
                channels.append(_channel(db, cid, groups.get(cid), saved, draft, run_id is not None))
            except (AttributeError, KeyError, ValueError, TypeError, OverflowError, StopIteration):
                channels.append({'channel_id': cid, 'source': 'unavailable', 'streams': []})
        return jsonify(channels=channels)
