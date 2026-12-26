"""Read-only comparisons of saved quality checks. No current inventory or live probes."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
import re

from sqlalchemy import and_, or_, select

from apps.database.models import ChannelHealth, Run
from .check_results import (
    PROBES, RUN_TYPES, iter_group_results, iter_result_groups, provider_id, safe_label,
)
from .run_classification import classify_job_outcome


def _number(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else None


def _timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return None


_REASON_CODES = set("""
    completed revived dead low_quality failed error timeout offline probe_failed unstable
    blank freeze blank_detected freeze_detected loop_detected silent_audio missing_bitrate
    incomplete_bitrate missing_bitrate_after_recheck revival_disabled skipped cached
    viewer_preempted active_viewer_protected grace_period adaptive_interval provider_capacity max_streams_reached
    shadow_watcher_capacity provider_usage_unavailable provider_profile_not_allowed
    provider_permissions_unverified connection_failed no_streams all_failed quality_failed
    black_screen frozen_video insufficient_data missing_video missing_audio
""".split())


def _code(*values):
    return next((v for v in values if isinstance(v, str) and v in _REASON_CODES), None)


def _metric(value):
    if type(value) in (float, int) and math.isfinite(value):
        return value
    if isinstance(value, str) and re.fullmatch(r'[\d.,xX ]{1,32}(?:\s*(?:[kKMGT]?b(?:it/|p)s|fps))?', value):
        return value
    return None


def _codec(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9._+-]{1,24}', value) else None


def _ordered_ids(stats, key, inputs):
    # Modern runs capture the checker's final selection. The historical table
    # only recorded its candidate order, never sort it again using scores.
    order = inputs.get('order')
    if isinstance(order, list):
        return order, 'selection'
    return [s.get('stream_id', s.get('id')) for s in stats.get(key) or [] if isinstance(s, dict)], 'report'


def _assignments(run, policies, details=None):
    for channel, stats, key in iter_result_groups(run, details=details):
        cid = _number(channel.get('channel_id'))
        inputs = stats.get('score_inputs') or {}
        policy = inputs.get('profile') or {}
        profile = _number(channel.get('profile_id')) or _number(policy.get('id'))
        if policy:
            policies[cid] = policy
        order, rank_source = _ordered_ids(stats, key, inputs)
        ranks = {_number(sid): i for i, sid in enumerate(order, 1)}
        for stream, sid, tags, unknown in iter_group_results(stats, key):
            sid = _number(sid)
            measured = 'unchecked' not in tags
            yield {
                'run_id': run.id, 'channel_id': cid, 'channel': safe_label(channel.get('channel_name')),
                'period_id': _number(channel.get('period_id')),
                'profile_id': profile, 'profile': safe_label(channel.get('profile_name')),
                'provider_id': provider_id(stream), 'provider': safe_label(stream.get('m3u_account')),
                'stream_id': sid, 'stream': safe_label(stream.get('stream_name') or stream.get('name')),
                'rank': ranks.get(sid) if sid is not None else None, 'rank_source': rank_source,
                'status': _code(stream.get('status')),
                'reason': _code(*(stream.get(k) for k in (
                    'skip_reason', 'quality_reason_detail', 'quality_reason', 'reason_detail', 'reason', 'dead_reason'
                ))),
                'timestamp': _timestamp(stream.get('checked_at') or stream.get('timestamp')),
                'measured': measured, 'outcomes': tags, 'unverified': unknown,
                'problem': bool({'failed', 'quality', *PROBES}.intersection(tags)) if measured else None,
                **{k: _metric(stream.get(k)) for k in ('resolution', 'fps', 'bitrate', 'score')},
                **{k: _codec(stream.get(k)) for k in ('video_codec', 'audio_codec')},
            }


def measured_assignments(run):
    """Include skipped assignments, explicitly labelled as unmeasured."""
    yield from _assignments(run, {})


def latest_channel_groups(db, channel_ids, run_id=None):
    """Newest saved measurement per channel. A pinned run never falls back to another."""
    wanted = {int(cid) for cid in channel_ids}
    found = {}
    if not wanted:
        return found
    query = db.query(Run).filter(Run.run_type.in_(RUN_TYPES))
    if run_id is not None:
        query = query.filter(Run.id == run_id)
    elif db.query(ChannelHealth.id).first() is not None:
        # All three current report writers index their channels. Only a
        # legacy database with no index needs a scan of retained reports.
        ids = select(ChannelHealth.run_id).where(ChannelHealth.channel_id.in_(wanted))
        query = query.filter(Run.id.in_(ids))
    for run in query.order_by(Run.timestamp.desc(), Run.id.desc()).yield_per(1):
        try:
            groups = list(iter_result_groups(run))
        except (ValueError, TypeError, AttributeError):
            # A damaged report must not prevent another channel from loading.
            # An explicitly pinned query cannot fall back to another run.
            continue
        for channel, stats, key in groups:
            cid = _number(channel.get('channel_id'))
            if isinstance(stats, dict) and cid in wanted and (run_id is not None or any(
                'unchecked' not in tags for _, _, tags, _ in iter_group_results(stats, key)
            )):
                found[cid] = (run, channel, stats, key)
                wanted.remove(cid)
        if not wanted:
            break
    return found


class RunView:
    """Parse each potentially large report only once per comparison."""
    def __init__(self, run):
        self.run = run
        self.policies = {}
        details = json.loads(run.raw_details or '{}') if run.run_type == 'automation_run' else None
        self.outcome = getattr(run, 'job_outcome', None) or classify_job_outcome(run.run_type, details)
        self.rows = list(_assignments(run, self.policies, details))
        self.channels = {r['channel_id'] for r in self.rows if r['measured']} - {None}
        self.periods = {r['period_id'] for r in self.rows} - {None}

    def eligible(self):
        return self.run.run_type == 'automation_run' and bool(self.channels) and self.outcome == 'completed'

    def comparable(self, other):
        if not self.eligible() or not other.eligible() or not self.channels.intersection(other.channels):
            return False
        # The same scheduled scope can gain or lose assignments. For legacy
        # entries without stable period IDs require exactly the same channels.
        if self.periods and other.periods:
            return self.periods == other.periods
        return self.channels == other.channels


def baseline_view(db, current):
    if not current.eligible():
        return None
    run = current.run
    earlier = or_(Run.timestamp < run.timestamp, and_(Run.timestamp == run.timestamp, Run.id < run.id))
    query = db.query(Run).filter(
        Run.run_type == 'automation_run', earlier,
        or_(Run.job_outcome.is_(None), Run.job_outcome.in_(('', 'completed'))),
    ).order_by(Run.timestamp.desc(), Run.id.desc())
    for candidate in query.yield_per(1):
        try:
            view = RunView(candidate)
        except (ValueError, TypeError, AttributeError):
            continue
        if current.comparable(view):
            return view
    return None


def find_baseline(db, current):
    """Last comparable completed Full Check, excluding partial and manual probes."""
    view = baseline_view(db, RunView(current))
    return view.run if view else None


def _identity(row):
    return row['channel_id'], row['stream_id']


def _change(now, old, comparable, ambiguous, profile_changed):
    if not now or not now['measured']:
        return 'missing'
    if not comparable:
        return 'no_baseline'
    if (not old or not old['measured'] or ambiguous
            or (old['provider_id'] and now['provider_id'] and old['provider_id'] != now['provider_id'])):
        return 'missing'
    if profile_changed:
        return 'profile_changed'
    if now['problem'] and old['problem']:
        return 'ongoing'
    # An untested detector is not evidence that the problem was absent.
    if (set(now['unverified']).intersection(old['outcomes'])
            or set(old['unverified']).intersection(now['outcomes'])):
        return 'missing'
    if now['problem']:
        return 'new'
    return 'recovered' if old['problem'] else 'unchanged'


def _channel_changes(rows):
    # Emit one matching assignment for each channel-level filter, so clicking
    # the count always yields exactly that many rows.
    if any(row['change'] in ('no_baseline', 'profile_changed') for row in rows):
        return
    old_top = [r for r in rows if r['previous'] and r['previous']['rank'] == 1]
    new_top = [r for r in rows if r['current'] and r['current']['rank'] == 1]
    if len(new_top) == len(old_top) == 1:
        now, old = new_top[0]['current'], old_top[0]['previous']
        if (now['measured'] and old['measured'] and now['stream_id'] is not None
                and old['stream_id'] is not None and now['stream_id'] != old['stream_id']
                and now['rank_source'] == old['rank_source']):
            new_top[0]['top_changed'] = True
            new_top[0]['previous_top_id'] = old['stream_id']
    if any(r['change'] == 'missing' or 'working' in r['current']['outcomes'] for r in rows):
        return
    prior = next((r for r in rows if 'working' in r['previous']['outcomes']), None)
    if prior:
        prior['last_working_lost'] = True


def compare_views(current, baseline):
    comparable = bool(baseline and current.comparable(baseline))
    old_rows = baseline.rows if comparable else []
    previous = {_identity(row): row for row in old_rows}
    counts = Counter(map(_identity, current.rows))
    old_counts = Counter(map(_identity, old_rows))
    results, groups = [], defaultdict(list)

    def append(now, old):
        cid, sid = key = _identity(now or old)
        ambiguous = None in key or counts[key] > 1 or old_counts[key] > 1
        changed = bool(now and old and (
            (now['profile_id'] and old['profile_id'] and now['profile_id'] != old['profile_id'])
            or (cid in current.policies and cid in baseline.policies and
                current.policies[cid] != baseline.policies[cid])
        ))
        row = dict(channel_id=cid, stream_id=sid, current=now, previous=old,
                   change=_change(now, old, comparable, ambiguous, changed), profile_changed=changed,
                   top_changed=False, last_working_lost=False)
        results.append(row)
        if comparable and cid is not None:
            groups[cid].append(row)

    for row in current.rows:
        append(row, previous.get(_identity(row)))
    for row in old_rows:
        if _identity(row) not in counts:
            append(None, row)
    for rows in groups.values():
        _channel_changes(rows)
    return results


def compare_runs(current, baseline):
    return compare_views(RunView(current), RunView(baseline) if baseline else None)


def get_run_comparison_response(*, request_args):
    from .comparison_api import comparison_response
    return comparison_response(request_args=request_args)
