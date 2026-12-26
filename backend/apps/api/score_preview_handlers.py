"""Read-only score requests. Never initialize the checker, UDI or a provider."""

from datetime import datetime, timezone
import math

from flask import jsonify

from apps.automation.automation_config_manager import get_automation_config_manager
from apps.core.stream_stats_utils import extract_stream_stats
from apps.database.connection import get_session
from apps.database.models import Channel, Stream, SystemSetting, channel_streams
from apps.stream.checker.bitrate import CheckerBitrateMixin
from apps.stream.checker.reliability_history import ReliabilityWindow
from apps.stream.checker.score_inputs import global_weights, positive_id, project_inputs, project_sample, score_profile
from apps.stream.checker.score_replay import replay
from apps.telemetry.check_results import iter_group_results, provider_id, safe_label
from apps.telemetry.run_comparison import latest_channel_groups


def _label(value):
    label = safe_label(value)
    return label if label and '?' not in label and '&' not in label else None


def _timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def score_channels_response(udi=None):
    rows = udi.cached_channel_labels() if udi is not None else None
    if rows is None:
        with get_session() as db:
            rows = db.query(Channel.id, Channel.name).all()
    channels = [{'id': cid, 'name': _label(name)} for cid, name in rows]
    channels.sort(key=lambda c: ((c['name'] or '').casefold(), c['id']))
    return jsonify(channels=channels)


def _inventory(db, cid, profile, udi):
    """Keep live cache and database membership separate. Neither proves past tie order."""
    data = dict(inventory=True, profile=profile, samples=[], sources=[], assigned=[], protected=[],
                custom=[], targeted=False, was_dead=[], dead=[], removed=[], order=[])
    labels = {}
    cached = udi.cached_channel_measurements(cid) if udi is not None else None
    if cached is None:
        channel_name = db.query(Channel.name).filter_by(id=cid).scalar()
        entries = db.query(
            Stream.id, Stream.name, Stream.m3u_account_id, Stream.stream_stats, Stream.stats_updated_at, Stream.is_stale,
        ).join(channel_streams, channel_streams.c.stream_id == Stream.id).filter(channel_streams.c.channel_id == cid)
    else:
        channel_name, entries = cached
    for sid, name, pid, raw, updated, stale in entries:
        labels[sid] = {'name': _label(name), 'measured_at': _timestamp(updated)}
        data['assigned'].append(sid)
        data['sources'].append([sid, provider_id({'m3u_account_id': pid})])
        stats = CheckerBitrateMixin._load_stream_stats_blob({'stream_stats': raw})
        if stale or not stats:
            continue
        metrics = extract_stream_stats({'stream_stats': stats})
        sample = project_sample({**stats, **metrics, 'stream_id': sid, 'cached': True})
        if sample.get('measurement_incomplete') or sample.get('bitrate_preserved_from_previous_measurement'):
            sample.pop('bitrate_kbps', None)
        data['samples'].append(sample)
    return data, labels, _label(channel_name)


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


def _preview_evidence(window, cid, data, labels, udi, *, event):
    """Bind playback only when the initialized local inventory confirms this same source."""
    local = udi.cached_reliability_sources(cid) if udi is not None else {}
    sources, excluded = {}, {}
    for sid, pid in data['sources']:
        label = labels.get(sid, {}).get('name')
        current_pid, name, fingerprint = local.get(sid, (pid, label, None))
        if event:
            excluded[sid] = {'state': 'event'}
        elif current_pid != pid or (name and label and _label(name) != label):
            excluded[sid] = {'state': 'identity_changed'}
        else:
            sources[sid] = pid, label or name, fingerprint
    return {**(window.evidence(cid, sources) if sources else {}), **excluded}


def _channel(db, cid, group, saved, draft, pinned, udi, *, window=None, compare=False):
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
        data, labels, name = _inventory(db, cid, saved or draft, udi)
        if not data['assigned']:
            return result
        result = {'channel_id': cid, 'source': 'inventory', 'name': name}
    if not data:
        return result
    evidence = None
    if window is not None:
        event = bool(group and (run.job_category == 'event_check' or stats.get('preflight_inspection')
                                or stats.get('is_epg_scheduled')))
        evidence = _preview_evidence(window, cid, data, labels, udi, event=event)
    if compare:
        result['reliability_preview'] = True
    accounts, samples = dict(data['sources']), {row['stream_id']: row for row in data['samples']}
    result['streams'] = [{
        **labels.get(sid, {}), 'stream_id': sid, 'sample': samples.get(sid),
        'account_id': accounts.get(sid), 'protected': sid in data['protected'], 'custom': sid in data['custom'],
    } for sid in dict.fromkeys([*data['assigned'], *accounts, *data['custom'], *labels])]

    def evaluate(profile):
        # A normal replay of an unchanged profile must be stable as new history arrives.
        original = not data.get('inventory') and not compare and profile == data['profile']
        return replay(data, profile, reliability_evidence=None if original else evidence)

    if saved or not data.get('inventory'):
        result['before'] = evaluate(saved or data['profile'])
    if draft:
        result['after'] = evaluate(draft)
    return result


def _profile(profile):
    if profile.get('scoring_weights') is None:
        # Constructing StreamCheckConfig here could trigger a config migration.
        with get_session() as db:
            setting = db.get(SystemSetting, 'stream_checker_config')
            scoring = (setting.value or {}).get('scoring', {}) if setting else {}
        profile = {**profile, 'scoring_weights': global_weights(scoring)}
    return score_profile(profile)


def score_preview_response(payload, udi=None):
    try:
        if (not isinstance(payload, dict) or set(payload) - {'channel_ids', 'run_id', 'profile_id', 'draft', 'reliability_preview'}
                or not isinstance(payload.get('channel_ids'), list) or not 1 <= len(payload['channel_ids']) <= 20):
            raise ValueError()
        ids = list(dict.fromkeys(positive_id(cid) for cid in payload['channel_ids']))
        run_id = positive_id(payload['run_id']) if 'run_id' in payload else None
        compare = payload.get('reliability_preview', False)
        if type(compare) is not bool or (compare and ('draft' not in payload or run_id is not None)):
            raise ValueError()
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
            if compare:
                # Isolate this one rule, keeping every other unsaved profile value constant.
                saved = {**draft, 'stream_checking': {**draft['stream_checking'], 'reliability_enabled': False}}
                draft['stream_checking']['reliability_enabled'] = True
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
        return jsonify(error='Select up to 20 channels and check the profile values.'), 400
    with get_session() as db:
        groups = latest_channel_groups(db, ids, run_id=run_id)
        current = draft and not run_id and any(
            profile and profile['stream_checking'].get('reliability_enabled') for profile in (draft, saved))
        window = ReliabilityWindow(ids) if current else None
        channels = []
        for cid in ids:
            try:
                channels.append(_channel(db, cid, groups.get(cid), saved, draft, run_id is not None, udi,
                                         window=window, compare=compare))
            except (AttributeError, KeyError, ValueError, TypeError, OverflowError, StopIteration):
                channels.append({'channel_id': cid, 'source': 'unavailable', 'streams': []})
        return jsonify(channels=channels)
