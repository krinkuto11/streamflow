"""Transient progress for a bounded measurement window, never persisted with the checker state."""

from contextlib import contextmanager
import re
import threading

from apps.telemetry.check_results import safe_label
from .batch_forecast import wait_reasons


def _label(value):
    # Display names are the only text accepted. Never fall back to a source,
    # account login, arbitrary scheduler reason or the worker's result payload.
    label = safe_label(value)
    if not label or re.search(
        r'@|//|/(?:live|movie|series)/|(?:user(?:name)?|login|secret|token|password|api[_-]?key)\s*[:=]|[\x00-\x1f]',
        label, re.I,
    ):
        return None
    return label.strip() or None


def active_overlap(state, channel_id=None):
    """Only the current primary may receive follow-up measurement callbacks."""
    if not isinstance(state, dict) or not state.get('active'):
        return None
    tracker = state.get('overlap_progress')
    if (isinstance(tracker, OverlapProgress) and tracker.generation == state.get('generation')
            and state.get('current_channel') == tracker.primary
            and (channel_id is None or channel_id == tracker.primary)):
        return tracker
    return None


def handoff_status(state, admitted):
    """Detach the head. Retain only a read-only view of admitted followers.

    Called under the service lock. No scheduler locks or source data are
    needed here. Late callbacks keep updating the same progress tracker.
    """
    tracker = active_overlap(state)
    state.pop('overlap_progress', None)
    state.pop('overlap_status_handoff', None)
    if tracker and any(member.handoff is not None and member.ahead for member in admitted):
        # A queued middle member can precede a later channel already measuring.
        state['overlap_status_handoff'] = tracker, tuple(member.second for member in admitted)


def status_channels(state):
    """The transfer view must never become an action target via active_overlap."""
    tracker = active_overlap(state)
    if tracker is not None:
        return tracker.snapshot()
    transfer = state.get('overlap_status_handoff')
    if not transfer or not state.get('active') or not state.get('channel_overlap_enabled'):
        return []
    tracker, admitted = transfer
    count = state.get('in_progress')
    if (tracker.generation != state.get('generation') or type(count) is not int
            or not 0 < count <= len(admitted) or state.get('current_channel') != admitted[0]):
        return []
    # Priority work can shrink the window before the next channel starts.
    expected = admitted[:count]
    rows = [row for row in tracker.snapshot() if row['channel_id'] in expected]
    if tuple(row['channel_id'] for row in rows) != expected:
        return []
    return rows if any(row['running'] or row['waiting'] or row['finished'] for row in rows) else []


def end_handoff_status(service, incoming):
    """Regular detail progress or a new window now owns the status display."""
    with service.lock:
        state = service.sync_batch_state
        if (state.get('generation') != incoming.generation or state.get('current_channel') != incoming.second
                or not state.get('active')):
            return
        state.pop('overlap_status_handoff', None)
        if active_overlap(state) is None and state['in_progress'] > 1:
            # A declined window returned the other members to the queue.
            state['in_progress'] = 1
            state['in_progress_streams_count'] = incoming.stream_count
            state['queued_streams_count'] = max(
                0, state['total_streams_count'] - state['processed_streams_count'] - incoming.stream_count,
            )


class OverlapProgress:
    """One state per source. Only disjoint stream IDs may share an admission round.

    The private lock never spans a probe, service call, DB access or scheduler
    operation. Status readers can therefore snapshot under the service lock.
    """

    def __init__(self, generation, first, second, account_names=None, *, following=()):
        self.generation = generation
        self.primary = first[0]
        self._lock = threading.Lock()
        self._channels = []
        self._owner = {}
        self._accounts = {}
        self._labels = {}
        self._states = {}
        self._waiting = {}
        self._released = set()
        self._followups = set()
        self._phase = 'saving'
        self._closed = set()
        self._probing = [0] * (2 + len(following))
        self._carried = []
        self._future = []
        self._overlapped = False
        for owner, (cid, name, streams) in enumerate((first, second, *following)):
            ids = []
            for stream in streams:
                sid = stream['id']
                # The admitted UDI account is authoritative, never a cached
                # provider_check report or a numeric-looking display name.
                account = stream.get('m3u_account_id') or stream.get('m3u_account')
                if type(account) is not int or account <= 0:
                    account = None
                self._owner[sid] = owner
                self._accounts[sid] = account
                if account not in self._labels:
                    self._labels[account] = _label((account_names or {}).get(account)) if account else None
                self._states[sid] = 'pending'
                ids.append(sid)
            self._channels.append((cid, _label(name), ids))

    @property
    def overlapped(self):
        with self._lock:
            return self._overlapped

    def _observe_locked(self):
        if ((self._probing[0] or any(live.is_set() for live in self._carried))
                and (any(self._probing[1:]) or any(live.is_set() for live in self._future))):
            self._overlapped = True

    def carry(self, live, *, following=False):
        with self._lock:
            (self._future if following else self._carried).append(live)
            self._observe_locked()

    @contextmanager
    def probing(self, sid):
        """Only overlapping analyzer invocations constitute evidence for the final report."""
        owner = self._owner.get(sid)
        with self._lock:
            counted = owner is not None and (owner not in self._closed or sid in self._followups)
            if counted:
                self._probing[owner] += 1
                self._observe_locked()
        try:
            yield
        finally:
            if counted:
                with self._lock:
                    self._probing[owner] -= 1

    def _transition(self, sid, state, reason=None, *, followup=False):
        with self._lock:
            if followup:
                if sid not in self._followups:
                    return
                if state == 'finished':
                    self._followups.remove(sid)
            elif (sid not in self._owner or self._owner[sid] in self._closed or sid in self._released
                  or self._states[sid] in ('finished', 'skipped')):
                return
            self._states[sid] = state
            self._waiting.pop(sid, None)
            if state == 'waiting':
                self._waiting[sid] = wait_reasons({'streams_detail': [
                    {'status': 'waiting_provider_limit', 'reason_detail': reason},
                ]})
            elif state == 'pending':
                self._released.add(sid)

    def start(self, sid, *, followup=False):
        self._transition(sid, 'running', followup=followup)

    def defer(self, sid, reason, *, followup=False):
        self._transition(sid, 'waiting', reason, followup=followup)

    def finish(self, sid, result=None, *, followup=False):
        # A skipped follow-up still has a measured initial result.
        skipped = not followup and isinstance(result, dict) and (
            result.get('provider_limit_skipped') or result.get('cached') or result.get('from_cache')
            or result.get('status') in ('cached', 'skipped', 'viewer_preempted')
        )
        self._transition(sid, 'skipped' if skipped else 'finished', followup=followup)

    def release(self, sid):
        """Speculation was declined or interrupted. Normal scheduling still owns this work."""
        self._transition(sid, 'pending')

    def _close_locked(self, owner):
        if owner in self._closed:
            return
        self._closed.add(owner)
        for sid in self._channels[owner][2]:
            if self._states[sid] in ('running', 'waiting'):
                self._states[sid] = 'pending'
                self._waiting.pop(sid, None)

    def primary_complete(self):
        """A may save or recheck while B's admitted probes are still in flight."""
        with self._lock:
            self._close_locked(0)

    def close_round(self):
        with self._lock:
            for owner in range(len(self._channels)):
                self._close_locked(owner)

    def begin_followup(self, phase, ids):
        with self._lock:
            if 0 not in self._closed:
                return
            self._phase = phase
            for sid in ids:
                if self._owner.get(sid) == 0 and self._states[sid] == 'finished':
                    self._followups.add(sid)
                    self._states[sid] = 'pending'

    def _row(self, cid, name, ids):
        counts = dict(pending=0, running=0, waiting=0, finished=0, skipped=0)
        reasons, accounts = set(), {}
        for sid in ids:
            state = self._states[sid]
            counts[state] += 1
            if state == 'waiting':
                reasons.update(self._waiting[sid])
            if state == 'running':
                account = self._accounts[sid]
                accounts[account] = accounts.get(account, 0) + 1
        return dict(channel_id=cid, channel_name=name, total=len(ids), **counts,
                    wait_reasons=sorted(reasons), accounts=[
                        dict(account_id=account, name=self._labels[account], running=count)
                        for account, count in accounts.items()
                    ])

    def snapshot(self):
        with self._lock:
            first, *following = [self._row(*channel) for channel in self._channels]
            for row in (first, *following):
                row['phase'] = 'measuring' if row['running'] or row['waiting'] else 'queued'
                if row is not first and not (row['running'] or row['waiting'] or row['pending']):
                    row['phase'] = 'awaiting_validation'
            if 0 in self._closed:
                first['phase'] = self._phase if self._followups else 'saving'
            elif not (first['pending'] or first['running'] or first['waiting']):
                busy = any(row['running'] or row['waiting'] for row in following)
                first['phase'] = 'waiting_for_pair' if busy else 'saving'
            return [first, *following]
