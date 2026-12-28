"""Durable maintenance pauses for the quality stage of regular Full Checks.

Only one cycle may own the checker. A manifest and the confirmed channel rows
live in the existing settings table. Nothing here changes the schedule or
acts as a retry queue. Only a recent, explicitly running quality stage can
resume at startup. In particular, never repeat publication after a crash.
"""
from datetime import datetime
from functools import cached_property
import hashlib
import json
import math
import re
import threading
import time

from apps.config.dispatcharr_config import get_dispatcharr_config
from apps.core.channel_overlap import DEFAULT_OVERLAP_LIMIT, effective_overlap_limit
from apps.database.connection import get_session
from apps.database.models import SystemSetting

MANIFEST = 'full-check:v1'
ROWS = MANIFEST + ':channel:'
RUNNING = MANIFEST + ':running'
STOP_REQUEST = 'automation_manual_stop_request'
MAX_AGE = 24 * 3600


class ResumeBlocked(RuntimeError):
    """The saved plan is incompatible. The message must be safe to display."""


def _saved_overlap_limit(plan):
    return effective_overlap_limit(plan.get('overlap'), plan.get('channel_overlap_limit')) if plan else 1


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def _dispatcharr_target():
    base = (get_dispatcharr_config().get_base_url() or '').rstrip('/')
    return fingerprint(base) if base else None


def scope(periods, profiles):
    """Include all participating assignments, even lower-priority periods."""
    return fingerprint([
        sorted((str(pid), entry['priority'], sorted(entry['channel_profile_ids'].items()))
               for (pid, _), entry in periods.items()),
        sorted((str(key), fingerprint({k: v for k, v in (profile or {}).items()
                                       if k not in ('name', 'description')})) for key, profile in profiles.items()),
    ])


def _account_identity(stream):
    """Canonical provider identity across flat and nested Dispatcharr payloads."""
    ids = set()
    for field in ('m3u_account_id', 'm3u_account'):
        value = stream.get(field)
        if isinstance(value, dict):
            value = value.get('id')
        if value in (None, ''):
            continue
        if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}', value.strip()):
            value = int(value)
        if type(value) is not int or value <= 0:
            return None
        ids.add(value)
    if not ids and stream.get('is_custom') is True:
        return 'custom'
    return ids.pop() if len(ids) == 1 else None


def inventory(udi, channel_id):
    """Bind the saved result to the post-write order, account and source."""
    channel = udi.get_channel_by_id(channel_id)
    if not isinstance(channel, dict) or not isinstance(channel.get('streams'), list):
        return None
    ids, identities = [], []
    for sid in channel['streams']:
        stream = udi.get_stream_by_id(sid)
        if not isinstance(stream, dict) or not stream.get('url'):
            return None
        account = _account_identity(stream)
        if account is None:
            return None
        ids.append(int(sid))
        identities.append((sid, account, stream.get('url'), stream.get('name')))
    return {'streams': ids, 'identity': fingerprint([channel.get('uuid'), channel.get('name'), identities])}


# Project report data, never serialize a whole response, profile, stream,
# arbitrary error, name, request header or stream URL. Recover labels from UDI.
_NUMBERS = set("""
    id channel_id stream_id provider_id m3u_account m3u_account_id profile_id
    good_streams_count dead_streams_count revived_streams_count blank_streams_count
    freeze_streams_count total_streams_count stream_count removed_count added_count
    bitrate_kbps bitrate fps source_fps score quality_score resolution_width resolution_height
    rank position previous_position new_position audio_tracks audio_track_count
    queue_s wait_s analysis_s preempted_s retries preemptions peak_per_channel duration_s
    checking_capacity global_limit provider_capacity viewers global_worker_limit active_viewers shadow_watchers
    viewer_preempted provider_usage_unavailable provider_profile_not_allowed provider_permissions_unverified
    silent_audio_confirmation_count silent_audio_confirmations silent_audio_track_count
    planned_skipped_count peak_probe_slots planned_streams_count retained_streams_count account_id
    overlap_admissions overlap_pairs overlap_streams
    recheck_wait_s recheck_preemptions recheck_queue_s recheck_analysis_s recheck_preempted_s
""".split())
_FLAGS = set("""
    success skipped from_cache provider_limit_skipped blank_detected freeze_detected
    silent_audio_detected silent_detected audio_silent is_hdr hdr is_dead changed
    silent_audio_probe_ran silent_audio_confirmed visual_probe_ran visual_probe_completed
    visual_probe_incomplete blank_probe_ran freeze_probe_ran loop_probe_ran loop_detected
    low_quality_detected failed_quality_check measurement_incomplete was_dead
""".split())
_GROUPS = set("""
    removed_streams streams checked_streams dead_streams revived_streams skipped_streams
    channel_visibility timing timings wait_reasons_s check_timing provider_check filtered_provider_checks
    recheck_wait_reasons_s
""".split())
_ENUMS = {
    'status', 'reason', 'reason_detail', 'skip_reason', 'dead_reason', 'quality_reason', 'quality_reason_detail',
    'silent_audio_action', 'measurement_incomplete_reason',
    'action', 'video_codec', 'audio_codec', 'codec', 'silent_audio_status',
}
_KNOWN = set("""
    completed failed success skipped incomplete_bitrate dead alive removed retained
    checked revived offline online none blank black freeze frozen low_quality unstable
    missing_bitrate missing_bitrate_after_recheck viewer_preempted cached probe_failed error
    report_only demote remove silence loop_detected revival_disabled adaptive_interval
    no_audio silent silent_audio audio_missing no_video no_data timeout provider_limit
    max_streams_reached checking_capacity provider_capacity hide show hidden ready
    h264 hevc h265 mpeg2video vp9 av1 aac mp2 mp3 ac3 eac3 opus
""".split())


def project(data):
    if isinstance(data, list):
        return [project(v) for v in data if isinstance(v, dict) or type(v) is int]
    if not isinstance(data, dict):
        return data if type(data) is int else None
    result = {}
    for key, value in data.items():
        if key == 'score_inputs':
            from apps.stream.checker.score_inputs import project_inputs
            inputs = project_inputs(value)
            if inputs:
                result[key] = inputs
        elif key in _GROUPS and isinstance(value, (list, dict)):
            result[key] = project(value)
        elif key == 'checked_at' and isinstance(value, str) and re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00', value):
            try:
                result[key] = datetime.fromisoformat(value).isoformat()
            except ValueError:
                continue
        elif key in _NUMBERS and type(value) in (int, float) and math.isfinite(value):
            result[key] = value
        elif key in ('id', 'stream_id', 'channel_id') and isinstance(value, str) and re.fullmatch(r'[0-9]{1,18}', value):
            result[key] = int(value)
        elif key in _FLAGS and type(value) is bool:
            result[key] = value
        elif key in _ENUMS and isinstance(value, str) and value in _KNOWN:
            result[key] = value
        elif key in ('fps', 'bitrate', 'resolution') and isinstance(value, str) and re.fullmatch(
                r'\d{1,8}(?:[.x]\d{1,6})?(?: (?:kbps|Mbps|fps))?', value):
            result[key] = value
    return result


def with_labels(data, udi):
    for group in _GROUPS:
        for row in data.get(group) or []:
            if isinstance(row, dict):
                sid = row.get('id', row.get('stream_id'))
                stream = udi.get_stream_by_id(sid) if sid else None
                if isinstance(stream, dict):
                    row['name'] = row['stream_name'] = stream.get('name', '')
    return data


class FullCheck:
    def __init__(self):
        self.lock = threading.RLock()
        self.owner = False
        self.requested = threading.Event()
        self.checkpoint = None
        self.confirmed = set()
        self.blocked = None
        self.notice = None
        self.accepting = False
        self.loaded = False
        self.pending_restart = None
        self.startup_checked = False
        self.running_target = None

    def _marker(self, plan, at):
        return dict(run_id=plan['run_id'], at=at, target=self.running_target)

    def _forget_restart(self):
        """Caller holds lock. Do this before acknowledging a pause or taking ownership."""
        with get_session() as db, db.begin():
            db.query(SystemSetting).filter_by(key=RUNNING).delete(synchronize_session=False)
        self.pending_restart = None

    def _restart_allowed(self, plan):
        target = _dispatcharr_target()
        with get_session() as db:
            row = db.get(SystemSetting, RUNNING)
            marker = row.value if row else None
            if not isinstance(marker, dict) or marker.get('run_id') != plan['run_id']:
                return False
            if not target or marker.get('target') != target:
                return False
            self.running_target = target
            at = marker.get('at')
            if type(at) not in (int, float) or not 0 <= time.time() - at <= MAX_AGE:
                return False
            setting = db.get(SystemSetting, 'auto_resume_full_check')
            if setting is not None and setting.value is not True:
                return False
            stop = db.get(SystemSetting, STOP_REQUEST)
            request = stop.value if stop else None
            return request is None or (
                isinstance(request, dict) and bool(request.get('run_id'))
                and str(request['run_id']) != str(plan['run_id'])
            )

    def prepare_restart(self):
        """Snapshot the interrupted run once, before starting the scheduler or serving requests."""
        with self.lock:
            if self.startup_checked:
                return
            self.startup_checked = True
            plan = self.load()
            if not plan or self.owner or self.blocked or plan['phase'] != 'quality_checking':
                return
            if self._restart_allowed(plan):
                self.pending_restart = plan['run_id']
            else:
                self._forget_restart()

    def restart_candidate(self):
        """Recheck the operator's settings, stop request and age after waiting for Dispatcharr."""
        with self.lock:
            if self.pending_restart and not self._restart_allowed(self.checkpoint):
                self._forget_restart()
            return self.pending_restart

    def prevent_restart(self):
        with self.lock:
            if self.checkpoint:
                self._forget_restart()

    def load(self):
        with self.lock:
            if not self.loaded:
                with get_session() as db:
                    row = db.get(SystemSetting, MANIFEST)
                    if row:
                        self.checkpoint = row.value
                        elapsed = db.get(SystemSetting, MANIFEST + ':elapsed')
                        if elapsed:
                            self.checkpoint['elapsed'] = elapsed.value
                        self.confirmed = {int(key[len(ROWS):]) for key, in db.query(SystemSetting.key)
                                          .filter(SystemSetting.key.startswith(ROWS))}
                        if self.checkpoint.get('phase') == 'preparing':
                            self.blocked = 'Playlist refresh or matching was interrupted. Review and discard the run.'
                        elif self.checkpoint.get('phase') not in ('before_actions', 'quality_checking'):
                            self.blocked = 'Publication may already have started. Check history before discarding.'
                self.loaded = True
            return self.checkpoint

    def claim(self, resume_id=None, *, automatic=False):
        with self.lock:
            if self.owner:
                return False
            if automatic and (not resume_id or self.restart_candidate() != resume_id):
                return False
            plan = self.load()
            if plan and (plan['run_id'] != resume_id or self.blocked):
                return False
            if resume_id and not plan:
                return False
            if resume_id:
                # Do not retry a failed validation on every boot. restore() re-arms
                # recovery only once the run can actually continue checking.
                self._forget_restart()
                if not automatic:
                    self.running_target = None
            self.owner = True
            self.notice = None
            self.requested.clear()
            return True

    def release(self):
        with self.lock:
            self.owner = self.accepting = False
            self.requested.clear()
            if self.checkpoint and self.checkpoint['phase'] == 'quality_checking':
                self._forget_restart()

    def request(self, run_id):
        with self.lock:
            if self.pending_restart and self.pending_restart == run_id:
                self._forget_restart()
                return True
            if not self.accepting or not self.checkpoint or self.checkpoint['run_id'] != run_id:
                return False
            self._forget_restart()
            self.requested.set()
            return True

    def close_admission(self):
        with self.lock:
            self.accepting = False
            return self.requested.is_set()

    def status(self, status):
        with self.lock:
            plan = self.load()
            paused = plan and not self.owner
            overlap_limit = _saved_overlap_limit(plan)
            pending = bool(self.pending_restart)
            status.update(can_pause=pending or (self.accepting and not self.requested.is_set()),
                          auto_resume_pending=pending,
                          pause_requested=self.requested.is_set(),
                          can_resume=bool(paused and not self.blocked), can_discard=bool(paused),
                          resume_blocked_reason=self.blocked,
                          channel_overlap_enabled=overlap_limit > 1, channel_overlap_limit=overlap_limit)
            if not paused:
                return status
            current, total = len(self.confirmed), len(plan['channels'])
            message = self.blocked or self.notice or 'Full Check paused. Resume or discard it before another run.'
            if pending:
                message = ('StreamFlow will resume this Full Check after refreshing the Dispatcharr inventory. '
                           'Choose Keep paused to resume manually later.')
            progress = dict(current=current, total=total, percent=int(100 * current / max(1, total)), message=message)
            status.update(state='paused', status='paused', stage='paused',
                          stage_label='Waiting for Dispatcharr' if pending else 'Paused',
                          active=False, run_id=plan['run_id'], started_at=plan['started_at'],
                          forced=plan['forced'], forced_period_id=plan['forced_period_id'],
                          duration_seconds=plan['elapsed'], elapsed_seconds=plan['elapsed'],
                          completed_at=None, progress=progress, **progress)
            return status

    def begin(self, status, *, periods, profiles, channels, targets, overlap, report, phase='quality_checking',
              channel_overlap_limit=DEFAULT_OVERLAP_LIMIT):
        limit = effective_overlap_limit(overlap, channel_overlap_limit)
        plan = dict(run_id=status['run_id'], phase=phase, started_at=status['started_at'],
                    forced=status['forced'], forced_period_id=status['forced_period_id'],
                    elapsed=status.get('duration_seconds') or 0, periods=[str(k[0]) for k in periods],
                    scope=scope(periods, profiles), channels=list(channels),
                    targets={str(k): [int(v) for v in values] for k, values in targets.items()},
                    overlap=limit > 1, channel_overlap_limit=limit, report=report)
        with self.lock:
            self.running_target = _dispatcharr_target() if phase == 'quality_checking' else None
            with get_session() as db, db.begin():
                if self.checkpoint and self.checkpoint['run_id'] == plan['run_id']:
                    db.merge(SystemSetting(key=MANIFEST, value=plan))
                else:
                    db.add(SystemSetting(key=MANIFEST, value=plan))
                if phase == 'quality_checking':
                    db.merge(SystemSetting(key=RUNNING, value=self._marker(plan, time.time())))
            self.checkpoint = plan
            self.confirmed.clear()
            self.accepting = phase == 'quality_checking'

    def restrict_overlap(self, limit):
        """A resume may reduce its saved ceiling, never increase it across pauses."""
        with self.lock:
            saved = _saved_overlap_limit(self.checkpoint)
            if limit >= saved:
                return saved
            plan = dict(self.checkpoint, overlap=limit > 1, channel_overlap_limit=limit)
            with get_session() as db, db.begin():
                db.merge(SystemSetting(key=MANIFEST, value=plan))
            self.checkpoint = plan
            return limit

    def check_scope(self, periods, profiles):
        if self.checkpoint['scope'] != scope(periods, profiles):
            raise ResumeBlocked('Profiles, priority or channel assignments changed. Discard and start a fresh run.')

    def record(self, udi, channel_id, result, elapsed):
        if (not isinstance(result, dict) or result.get('success') is False or result.get('error')
                or result.get('aborted') or result.get('skipped')):
            return
        current = inventory(udi, channel_id)
        if current is None:
            return
        saved = dict(result=project(result), inventory=current, at=time.time())
        with self.lock:
            with get_session() as db, db.begin():
                db.merge(SystemSetting(key=ROWS + str(channel_id), value=saved))
                # Elapsed time is kept with the completed row to avoid rewriting
                # the manifest (potentially thousands of channel IDs) per save.
                db.merge(SystemSetting(key=MANIFEST + ':elapsed', value=elapsed))
                # UPDATE only. A late channel completion must never undo a pause or stop.
                db.query(SystemSetting).filter_by(key=RUNNING).update(
                    {'value': self._marker(self.checkpoint, saved['at'])},
                    synchronize_session=False)
            self.checkpoint['elapsed'] = elapsed
            self.confirmed.add(channel_id)

    def restore(self, udi, channels):
        plan = self.checkpoint
        target = _dispatcharr_target()
        if self.running_target and self.running_target != target:
            raise ResumeBlocked('Dispatcharr changed during recovery. Review the saved run.')
        self.running_target = target
        if set(plan['channels']) != set(channels):
            raise ResumeBlocked('The selection changed or a channel is monitored. Review it before starting again.')
        valid, expired = {}, []
        now = time.time()
        with get_session() as db, db.begin():
            for row in db.query(SystemSetting).filter(SystemSetting.key.startswith(ROWS)):
                cid = int(row.key[len(ROWS):])
                saved = row.value
                if (cid in self.confirmed and saved['inventory'] and 0 <= now - saved['at'] <= MAX_AGE
                        and inventory(udi, cid) == saved['inventory']):
                    valid[cid] = with_labels(saved['result'], udi)
                else:
                    expired.append(cid)
                    db.delete(row)
            db.merge(SystemSetting(key=RUNNING, value=self._marker(plan, now)))
        with self.lock:
            self.confirmed.difference_update(expired)
            self.accepting = True
        return valid

    def publishing(self, phase='publishing'):
        with self.lock:
            if self.checkpoint:
                plan = dict(self.checkpoint, phase=phase)
                with get_session() as db, db.begin():
                    db.merge(SystemSetting(key=MANIFEST, value=plan))
                self.checkpoint = plan

    def clear(self):
        with self.lock:
            if self.checkpoint:
                with get_session() as db, db.begin():
                    db.query(SystemSetting).filter(
                        (SystemSetting.key == MANIFEST) | SystemSetting.key.startswith(MANIFEST + ':')
                    ).delete(synchronize_session=False)
            self.checkpoint = self.blocked = self.notice = None
            self.pending_restart = None
            self.confirmed.clear()
            self.accepting = False
            self.requested.clear()


class FullCheckControl:
    """Keep schedule ticks and manual triggers out of an owned or paused cycle."""

    MANUAL_STOP_REQUEST_KEY = STOP_REQUEST

    @cached_property
    def full_check(self):
        return FullCheck()

    def maintenance_action(self, action, run_id, *, automatic=False):
        check = self.full_check
        if action == 'pause':
            return check.request(run_id)
        with check.lock:
            plan = check.load()
            if not plan or check.owner or plan['run_id'] != run_id:
                return False
            if action == 'discard':
                periods = {(pid, ''): {} for pid in plan['periods']}
                self._clear_scheduler_retries(periods)
                self._advance_period_run_timestamps(periods, 'aborted', manual_stop=True)
                self._ensure_run_status_fields()
                with self._run_status_lock:
                    self._run_status['run_id'] = run_id
                check.clear()
                self._update_run_status(state='aborted', stage='aborted', stage_label='Discarded',
                                        message='Saved Full Check discarded.')
                return True
            if action != 'resume' or not check.claim(run_id, automatic=automatic):
                return False
        try:
            threading.Thread(target=self._run_claimed_cycle, args=(plan['forced'], plan['forced_period_id'], plan),
                             name='automation-resume', daemon=True).start()
        except Exception:
            check.release()
            raise
        return True

    def run_automation_cycle(self, forced=False, forced_period_id=None):
        if self.full_check.claim():
            return self._run_claimed_cycle(forced, forced_period_id, None)

    def _run_claimed_cycle(self, forced, forced_period_id, resume):
        check = self.full_check
        try:
            return self._execute_automation_cycle(forced, forced_period_id, resume)
        except ResumeBlocked as exc:
            check.blocked = str(exc)
        finally:
            try:
                if check.checkpoint:
                    if check.checkpoint['phase'] == 'publishing':
                        check.blocked = check.blocked or 'Publication may already have started. Check history before discarding.'
                    elif self._is_manual_stop_requested() or self._run_status.get('state') == 'aborted':
                        check.clear()
                    elif check.checkpoint['phase'] == 'preparing':
                        check.blocked = 'Preparation was interrupted. Review the run before discarding.'
                    if check.checkpoint:
                        if self._run_status.get('state') in ('queued', 'skipped'):
                            check.notice = self._run_status.get('message')
                        self._update_run_status(state='paused', stage='paused', stage_label='Paused',
                                                message=check.blocked or check.notice or 'Full Check paused.')
            finally:
                check.release()
