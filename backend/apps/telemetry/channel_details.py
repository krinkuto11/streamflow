"""One cached channel and a bounded, channel-scoped view of saved checks."""
from datetime import timezone
import json
import re
from types import SimpleNamespace

from flask import jsonify
from sqlalchemy import case

from apps.channels.active_profile import automation_profile_summary
from apps.database.connection import get_session
from apps.database.models import ChannelHealth, ChannelRegexConfig, Run
from apps.telemetry.check_results import RUN_TYPES

HISTORY_LIMIT = 7
EVENTS = {
    'Quality Check': ('good_streams_count', 'dead_streams_count', 'skipped_streams_count', 'revived_streams_count'),
    'Validation': ('removed_count',), 'Assignment': ('added_count',),
    'Channel Visibility': (), 'Playlist Refresh': ('failed_refresh_requests',),
}


def _id(value):
    if isinstance(value, dict):
        value = value.get('id')
    if re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) and int(value) < 2 ** 63:
        return int(value)
    return None


def _label(value, limit=256):
    if isinstance(value, str) and not re.search(r'://|(?:api[_-]?key|token|password)\s*=|bearer\s', value, re.I):
        return value[:limit]
    return None


def _timestamp(value):
    if value is not None:
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return None


def _current(udi, configs, cid):
    if not udi.is_initialized():
        return None
    channel = udi.get_channel_by_id(cid, fetch_if_missing=False)
    if not channel:
        return None
    group = channel.get('channel_group_id') or channel.get('group_id')
    profile = automation_profile_summary(configs, cid, group)
    epg = configs.get_effective_epg_scheduled_profile(cid, group) or {}
    streams = []
    for position, identifier in enumerate(channel.get('streams') or [], 1):
        sid = _id(identifier)
        stream = (udi.get_stream_by_id(sid) if sid else None) or {}
        streams.append(dict(
            position=position, id=sid, name=_label(stream.get('name')),
            provider_id=_id(stream.get('m3u_account_id')) or _id(stream.get('m3u_account')),
        ))
    return dict(name=_label(channel.get('name')), group_id=_id(group),
                profile=_label(profile.get('profile_name')), period=_label(profile.get('period_name')),
                profile_id=_id(profile.get('profile_id')), source=profile.get('source'),
                epg=_label(epg.get('name')), streams=streams)


def _rules(db, cid):
    config = db.get(ChannelRegexConfig, str(cid))
    if not config:
        return None
    return dict(enabled=config.enabled, tvg=config.match_by_tvg_id, rules=[
        dict(pattern=_label(p.pattern, 512), priority=p.step_order, providers=p.m3u_accounts)
        for p in config.patterns
    ])


def _events(channels):
    for channel in channels:
        for step in channel.get('steps') or []:
            kind = step.get('step')
            if kind not in EVENTS:
                continue
            details = step.get('details') or {}
            counts = {k: details[k] for k in EVENTS[kind] if type(details.get(k)) is int}
            state = step.get('status')
            yield dict(step=kind, status=state if state in ('success', 'failed', 'warning', 'skipped') else None,
                       counts=counts, error=bool(details.get('error')),
                       stream_ids=[sid for s in (details.get('streams') or []) if isinstance(s, dict)
                                   and (sid := _id(s.get('id') or s.get('stream_id')))])


def _scope(record, cid):
    """Reuse the comparison parser on the selected channel only. Never return the raw report."""
    from apps.telemetry.run_comparison import measured_assignments

    run = SimpleNamespace(id=record.id, run_type=record.run_type, timestamp=record.timestamp,
                          job_outcome=record.job_outcome, raw_subentries=None, raw_details=None)
    def matches(rows):
        return [r for r in rows or [] if isinstance(r, dict) and _id(r.get('channel_id')) == cid]

    if run.run_type == 'automation_run':
        report = json.loads(record.payload or '{}')
        periods = report.get('periods') or (report.get('summary') or {}).get('periods') or []
        scoped = [dict(period_id=p.get('period_id'), channels=matches(p.get('channels'))) for p in periods]
        channels = [ch for p in scoped for ch in p['channels']]
        run.raw_details = json.dumps({'periods': scoped})
    else:
        groups = json.loads(record.payload or '[]')
        channels = [ch for g in groups if g.get('group') == 'check' for ch in matches(g.get('items'))]
        run.raw_subentries = json.dumps([{'group': 'check', 'items': channels}])
    if not channels:
        return None
    events = list(_events(channels))
    if run.run_type != 'automation_run':
        events.append(dict(step='Quality Check', status=run.job_outcome, counts={}, stream_ids=[]))
    rows = list(measured_assignments(run))
    for row in rows:
        for key in ('channel', 'stream', 'provider', 'profile'):
            row[key] = _label(row.get(key))
    return dict(run_id=run.id, timestamp=_timestamp(run.timestamp), type=run.run_type,
                channel=_label(channels[0].get('channel_name')), events=events, results=rows)


def _history(db, cid, selected):
    # The channel index limits the scan. Load just one JSON column and one report at a time.
    ids = db.query(ChannelHealth.run_id).filter(ChannelHealth.channel_id == cid).distinct()
    recent = db.query(Run.id).filter(Run.id.in_(ids), Run.run_type.in_(RUN_TYPES)).order_by(
        Run.timestamp.desc(), Run.id.desc()).limit(HISTORY_LIMIT + 1).all()
    run_ids = [r.id for r in recent[:HISTORY_LIMIT]]
    if selected and selected not in run_ids:
        run_ids.append(selected)
    result, unreadable = [], []
    for rid in run_ids:
        payload = case((Run.run_type == 'automation_run', Run.raw_details), else_=Run.raw_subentries)
        record = db.query(Run.id, Run.timestamp, Run.run_type, Run.job_outcome, payload.label('payload')).filter(
            Run.id == rid, Run.run_type.in_(RUN_TYPES)).first()
        if record:
            try:
                entry = _scope(record, cid)
            except (ValueError, KeyError, TypeError, AttributeError):
                unreadable.append(rid)
                continue
            if entry:
                result.append(entry)
    return result, unreadable, len(recent) > HISTORY_LIMIT


def channel_details_response(channel_id, args, get_udi, get_config):
    selected = _id(args.get('run_id'))
    if not _id(channel_id) or ('run_id' in args and not selected):
        return jsonify(error='Invalid channel or run ID.'), 400
    with get_session() as db:
        history, unreadable, more = _history(db, channel_id, selected)
        if selected and not any(r['run_id'] == selected for r in history):
            return jsonify(error='Selected run data is unavailable for this channel.'), 404
        rules = _rules(db, channel_id)
    current = _current(get_udi(), get_config(), channel_id)
    if not current and not history and not rules:
        return jsonify(error='Unknown channel.'), 404
    response = jsonify(channel_id=channel_id, current=current, matching=rules, history=history,
                       unreadable=unreadable, more=more, selected=selected or (history[0]['run_id'] if history else None))
    response.headers['Cache-Control'] = 'no-store'
    return response
