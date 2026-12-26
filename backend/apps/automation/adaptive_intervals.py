"""Opt-in scheduling policy for regular full-channel checks."""
import hashlib
import json
import logging
import time

from apps.core.stream_stats_utils import extract_stream_stats
from apps.database import connection
from apps.database.models import SystemSetting

logger = logging.getLogger(__name__)
GRACE_SECONDS = 2 * 3600


def validate_adaptive_intervals(value):
    """Validate a supplied policy. Missing settings remain absent on old profiles."""
    if not isinstance(value, dict) or set(value) != {'enabled', 'stable_hours', 'full_hours'}:
        raise ValueError('adaptive_intervals requires enabled, stable_hours and full_hours')
    if type(value['enabled']) is not bool:
        raise ValueError('adaptive_intervals.enabled must be a boolean')
    stable, full = value['stable_hours'], value['full_hours']
    if type(stable) is not int or not 3 <= stable <= 72:
        raise ValueError('adaptive_intervals.stable_hours must be an integer from 3 to 72')
    if type(full) is not int or not 6 <= full <= 168 or full < stable:
        raise ValueError('adaptive_intervals.full_hours must be 6 to 168 hours and at least stable_hours')
    return dict(value)


def enabled(checking):
    """Malformed legacy values never silently opt a profile in."""
    if (not isinstance(checking, dict) or checking.get('check_all_streams') is not True
            or 'adaptive_intervals' not in checking):
        return False
    try:
        return validate_adaptive_intervals(checking.get('adaptive_intervals'))['enabled']
    except ValueError:
        return False


def _now():
    return int(time.time())


def _identity(stream, plan):
    # Retain neither the URL (which may contain credentials) nor the stream name.
    source = [stream['id'], stream.get('url'), stream.get('name'),
              stream.get('m3u_account_id') or stream.get('m3u_account'), plan.fingerprint]
    return hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode()).hexdigest()


def _status(row):
    # Native probes report "OK", while ranked rows use lowercase status codes.
    status = row.get('status')
    return '' if status is None else str(status).strip().lower()


def _observed(row):
    return (_status(row) not in ('cached', 'skipped', 'viewer_preempted', 'preempted', 'aborted')
            and not any(row.get(k) for k in ('cached', 'from_cache', 'provider_limit_skipped',
                                             'preempted', 'skip_reason', 'aborted')))


def _healthy(row, plan):
    if _status(row) not in ('', 'completed', 'success', 'alive', 'ok'):
        return False
    if any(row.get(k) for k in (
        'failed_quality_check', 'error', 'measurement_incomplete', 'bitrate_recheck_required',
        'bitrate_preserved_from_previous_measurement', 'ffmpeg_error_detected', 'loop_detected',
        'silent_audio_detected', 'silent_audio_confirmed', 'blank_detected', 'freeze_detected',
        'visual_probe_incomplete',
    )):
        return False
    if (row.get('dead_reason') or row.get('audio_stream_present') is False
            or row.get('ffmpeg_exit_code') not in (None, 0)
            or any(row.get(k) not in (None, '', 'none') for k in ('quality_reason', 'quality_reason_detail'))):
        return False
    if row.get('visual_probe_ran') and row.get('visual_probe_completed') is False:
        return False
    for detector in ('blank', 'freeze'):
        if plan.params.get(detector + '_check_enabled') and row.get(detector + '_detected') is not False:
            return False
    if plan.policy and row.get('silent_audio_detected') is not False:
        return False
    health = row.get('audio_health')
    if health is not None and (not isinstance(health, dict) or health.get('warnings') or health.get('reason') != 'none'):
        return False
    stats = extract_stream_stats({'stream_stats': row})
    return (stats['resolution'] not in (None, '', 'N/A', '0x0')
            and (stats['bitrate_kbps'] or 0) > 0 and (stats['fps'] or 0) > 0)


class AdaptiveCycle:
    """One channel, one winning profile. Only scheduled checks own these clocks."""

    def __init__(self, channel_id, profile_id, streams, plans, options):
        self.started = _now()
        self.key = f'adaptive-intervals:v1:{int(channel_id)}:{int(profile_id)}'
        self.plans = plans
        self.options = options
        self.identities = {s['id']: _identity(s, plans[s['id']]) for s in streams}
        self.deferred = set()
        self.reuse = set()
        with connection.get_session() as db:
            row = db.get(SystemSetting, self.key)
            state = row.value if row else {}
        self.full_at = state.get('full_at', self.started)
        if type(self.full_at) is not int or not 0 < self.full_at <= self.started:
            self.full_at = 0
        self.previous = {}
        for sid, identity in self.identities.items():
            saved = state.get('sources', {}).get(str(sid))
            if (isinstance(saved, dict) and saved.get('source') == identity
                    and type(saved.get('at')) is int and 0 < saved['at'] <= self.started
                    and type(saved.get('good')) is int and 0 <= saved['good'] <= 2):
                self.previous[sid] = saved
        self.initial = not state

    def select(self, service, streams, assigned, protected, grace_ids, grace_started, changed):
        for sid in changed:
            self.previous.pop(sid, None)
        if self.started - self.full_at >= self.options['full_hours'] * 3600:
            return
        assigned_set = set(assigned)
        first = next((sid for sid in assigned if sid in self.identities and sid not in protected), None)
        for stream in streams:
            sid = stream['id']
            if sid in protected or sid not in assigned_set or sid in changed:
                continue
            previous = self.previous.get(sid)
            if not previous:
                # Import the existing two-hour grace window once. Later queue
                # checks cannot keep an unmeasured assignment immune forever.
                if (self.initial and sid in grace_ids and grace_started
                        and 0 <= self.started - grace_started < GRACE_SECONDS):
                    self.reuse.add(sid)
                    self.previous[sid] = dict(source=self.identities[sid], at=grace_started, good=0)
                continue
            age = self.started - previous['at']
            if sid in grace_ids and age < GRACE_SECONDS:
                self.reuse.add(sid)
                continue
            if sid == first or age >= self.options['stable_hours'] * 3600 or previous['good'] < 2:
                continue
            if not stream.get('url') or service.dead_streams_tracker.is_dead(stream['url']):
                self.previous.pop(sid, None)
                continue
            stats = service._load_stream_stats_blob(stream)
            plan = self.plans[sid]
            if (not plan.matches(stats) or not _healthy(stats, plan)
                    or service._is_stream_dead({**stats, **extract_stream_stats(stream)},
                                               threshold_config=plan.thresholds)[0]):
                self.previous.pop(sid, None)
                continue
            self.deferred.add(sid)
            self.reuse.add(sid)

    def complete(self, results, excluded, stats_saved):
        """Publish only after the guarded channel commit. Never renew a cached sample."""
        try:
            sources = {str(sid): self.previous[sid] for sid in self.reuse if sid in self.previous}
            observed = set()
            for row in results:
                sid = row.get('stream_id')
                if sid not in self.identities or not stats_saved or not _observed(row):
                    continue
                observed.add(sid)
                healthy = sid not in excluded and _healthy(row, self.plans[sid])
                prior = self.previous.get(sid, {}).get('good', 0)
                sources[str(sid)] = dict(source=self.identities[sid], at=self.started,
                                         good=min(2, prior + 1) if healthy else 0)
            full = self.started if observed == set(self.identities) else self.full_at
            with connection.get_session() as db, db.begin():
                db.merge(SystemSetting(key=self.key, value={'full_at': full, 'sources': sources}))
        except Exception:
            logger.warning('Could not retain adaptive check evidence. No measurement deadline was extended.')


def prepare_adaptive(service, *, channel_id, profile_id, checking, streams, plans, assigned, protected,
                     grace_ids, grace_started, changed):
    """A missing or incompatible plan always falls back to regular measurement."""
    if not enabled(checking):
        return None
    try:
        cycle = AdaptiveCycle(channel_id, profile_id, streams, plans, checking['adaptive_intervals'])
        cycle.select(service, streams, assigned, protected, grace_ids, grace_started, changed)
        return cycle
    except Exception:
        logger.warning('Adaptive check history unavailable. Using the regular check.')
        return None
