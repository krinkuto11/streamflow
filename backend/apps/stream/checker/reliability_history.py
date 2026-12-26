"""Batch-scoped, bounded historical evidence for scoring. Never modify a source or a run."""

from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import json
import logging

from sqlalchemy import case

from apps.database import connection
from apps.database.models import Run
from apps.stream.playback_stability_service import get_playback_stability_service, source_fingerprint
from apps.telemetry.check_results import iter_result_groups, provider_id, safe_label
from .reliability import measurement


_LOG = logging.getLogger(__name__)
MAX_REPORTS = 64
batch_window = ContextVar('batch_reliability', default=None)
epg_check = ContextVar('epg_reliability', default=False)


def _id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _name(value):
    return (safe_label(value) or '').strip().casefold()


def _observations(run):
    """Collapse repeat appearances in one report and require healthy provider controls."""
    details = json.loads(run.raw_details or '{}')
    outage = (run.job_outcome not in ('completed', None) or details.get('error')
              or details.get('failed_refresh_requests') or details.get('provider_refresh_failed_count')
              or details.get('connectivity_failure') or details.get('degraded_count'))
    event = run.job_category == 'event_check' or details.get('event_identity')
    entries, healthy, problems = {}, defaultdict(set), defaultdict(set)
    for channel, stats, key in iter_result_groups(run, details=details):
        cid = _id(channel.get('channel_id'))
        data = stats.get('score_inputs') or {}
        if not cid or data.get('version') != 1:
            continue
        ids = dict(data.get('sources') or [])
        measured = {_id(item.get('stream_id')): item for item in stats.get(key) or [] if isinstance(item, dict)}
        examined = set()
        for sample in data.get('samples') or []:
            sid = _id(sample.get('stream_id'))
            if not sid:
                continue
            examined.add(sid)
            item = measured.get(sid, {})
            account, name = _id(ids.get(sid)), _name(item.get('stream_name') or item.get('name'))
            if provider_id(item) not in (None, account):
                account = None
            kind = measurement(sample)
            if event or stats.get('preflight_inspection') or stats.get('is_epg_scheduled'):
                kind = 'events'
            elif outage or stats.get('error') or stats.get('connectivity_failure'):
                kind = 'outages'
            elif item.get('from_cache') or item.get('provider_limit_skipped') or item.get('skip_reason'):
                kind = 'unchecked'
            if (cid, sid) in entries and entries[cid, sid] != (account, name, kind):
                # Contradictory assignments are not independent measurements.
                kind = 'unchecked'
            entries[cid, sid] = (account, name, kind)
        for sid, account in ids.items():
            if _id(sid) and sid not in examined:
                entries.setdefault((cid, sid), (_id(account), None, 'unchecked'))
    for (_, sid), (account, _, kind) in entries.items():
        if kind == 'healthy':
            healthy[account].add(sid)
        elif kind in ('issues', 'outages'):
            problems[account].add(sid)
    controls = {account: len(values - problems[account]) for account, values in healthy.items()}
    for key, (account, name, kind) in entries.items():
        if kind == 'issues':
            # A single failed route cannot prove that the entire provider was working.
            if controls.get(account, 0) < len(problems[account]):
                kind = 'outages'
        yield key, account, name, kind


class ReliabilityWindow:
    """Read the most recent full/batch reports once, only when requested by a profile."""

    def __init__(self, channel_ids=None):
        self.channels = set(channel_ids) if channel_ids is not None else None
        self.history = {}
        self.bindings = {}
        self.reports = 0
        self.capped = self.loaded = self.failed = False
        self.playback = None

    def _record(self, run):
        stamp = int(run.timestamp.replace(tzinfo=timezone.utc).timestamp())
        for key, account, name, kind in _observations(run):
            if self.channels is not None and key[0] not in self.channels:
                continue
            row = self.history.setdefault(key, {'checks': 0, 'issues': 0})
            previous, label = self.bindings.setdefault(key, (account, name))
            if not account or account != previous or (name and label and name != label):
                row['boundary'] = True
            if row.get('boundary'):
                continue
            if name and not label:
                self.bindings[key] = account, name
            if kind in ('healthy', 'issues'):
                row['checks'] += 1
                row['issues'] += int(kind == 'issues')
                row['first'] = stamp
                row.setdefault('last', stamp)
            else:
                row[kind] = row.get(kind, 0) + 1

    def _load(self):
        self.loaded = True
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            with connection.get_session() as db:
                runs = db.query(
                    Run.timestamp, Run.run_type, Run.job_outcome, Run.job_category, Run.raw_details,
                    case((Run.run_type == 'batch_stream_check', Run.raw_subentries)).label('raw_subentries'),
                ).filter(
                    Run.run_type.in_(('automation_run', 'batch_stream_check')),
                    Run.timestamp >= now - timedelta(days=7), Run.timestamp <= now,
                ).order_by(Run.timestamp.desc(), Run.id.desc()).limit(MAX_REPORTS + 1).yield_per(1)
                for run in runs:
                    if self.reports >= MAX_REPORTS:
                        self.capped = True
                        break
                    self.reports += 1
                    self._record(run)
        except Exception:
            self.failed = True
            _LOG.warning('Reliability history unavailable. Keeping existing scores.')

    def evidence(self, channel_id, sources, *, separate=False):
        if not self.loaded:
            self._load()
        if self.failed:
            return {sid: {'state': 'unavailable'} for sid in sources}
        if not separate and self.playback is None:
            try:
                self.playback = get_playback_stability_service().reliability_snapshot()
            except Exception:
                self.playback = {}
                _LOG.warning('No Playback Stability history available for reliability scoring.')
        result = {}
        for sid, (account, name, fingerprint) in sources.items():
            key = channel_id, sid
            pid, old_name = self.bindings.get(key, (account, None))
            if not account:
                result[sid] = {'state': 'unverified'}
                continue
            if pid != account or (old_name and _name(name) and old_name != _name(name)):
                result[sid] = {'state': 'identity_changed'}
                continue
            row = self.history.get(key, {})
            result[sid] = {'reports': self.reports, 'capped': self.capped,
                           **{k: v for k, v in row.items() if k != 'boundary'}}
            if fingerprint and not separate and not row.get('boundary'):
                result[sid].update(self.playback.get((sid, fingerprint), {}))
        return result


def live_evidence(channel_id, streams, run_mode, event, weights, *, queue_window=None):
    if event or epg_check.get() or any(tag in (run_mode or '') for tag in ('teamarr', 'epg', 'event')):
        return {s['id']: {'state': 'event'} for s in streams}
    sources = {s['id']: (provider_id(s), s.get('name'), source_fingerprint(s)) for s in streams}
    window = queue_window or batch_window.get() or ReliabilityWindow([channel_id])
    return window.evidence(channel_id, sources, separate=(weights or {}).get('use_playback_stability') is True)
