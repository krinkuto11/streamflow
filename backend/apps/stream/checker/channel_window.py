"""Bounded look-ahead for three or four adjacent automation channels."""

import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from .channel_overlap import ChannelPair, _fingerprint, _identity, _route_identity
from .overlap_progress import OverlapProgress
from .probe_handoff import ProbeHandoff
from .spare_capacity import account_id, spare_candidates

logger = logging.getLogger("apps.stream.stream_checker_service")

_parked = ContextVar('parked_overlap_probes', default=None)
_PRIORITY_HANDOFF_SECONDS = 0.25


@contextmanager
def priority_checks(parked):
    """Track only synchronous checks actually admitted during this queue drain."""
    token = _parked.set(parked)
    try:
        yield
    finally:
        _parked.reset(token)


def supersede_parked(channel_id, results):
    """A later priority measurement wins, even on a different channel."""
    parked = _parked.get()
    if not parked:
        return
    probes = [row for row in results if not (
        row.get('provider_limit_skipped') or row.get('cached') or row.get('status') == 'cached'
    )]
    if not probes:
        return
    parked.pop(channel_id, None)
    ids = {row['stream_id'] for row in probes}
    urls = {row['stream_url'] for row in probes if row.get('stream_url')}
    for cid, member in tuple(parked.items()):
        member.results = [row for row in member.results
                          if row['stream_id'] not in ids and row.get('stream_url') not in urls]
        if not member.results:
            parked.pop(cid)


def discard_pending(pending):
    """Stop measurement workers before releasing the batch or running priority work."""
    for member in pending.values():
        member.cancel.withdrawn.set()
    for member in pending.values():
        member.close()
    pending.clear()


def park_pending(pending):
    """Close all pools first. Keep only confirmed raw results, never reservations."""
    members = tuple(pending.items())
    # One shared probe polling interval for the entire window. A probe that
    # just finished reading may still be publishing its result. Viewer
    # preemption stays active throughout, and no new work is admitted here.
    deadline = time.monotonic() + _PRIORITY_HANDOFF_SECONDS
    for _, member in members:
        if member.handoff is not None and not member.cancel.is_set():
            member.handoff.wait_for_results(deadline)
    discard_pending(pending)
    return {cid: member for cid, member in members if member.park()}


class _Pools:
    """One shared reservation budget, independent joins at each checkpoint."""

    def __init__(self, members, slots):
        self.members = tuple(members)
        self.slots = slots

    def options(self):
        pools = {}
        for member in self.members:
            pool = member.handoff.options()['spare_executor']
            pools.update(dict.fromkeys(member.plans, pool))
        return dict(probe_slots=self.slots, spare_executor=pools,
                    spare_signal=self.members[0].handoff.spare_signal)

    def claimed(self):
        return set().union(*(member.handoff.claimed() for member in self.members))

    def drain(self, *, cancel=False):
        if cancel:
            for member in self.members:
                member.cancel.withdrawn.set()
        for member in self.members:
            member.handoff.drain(cancel=cancel)


class ChannelWindow(ChannelPair):
    """Only the head scores or writes. The next channels own measurement results.

    The batch passes the pending members to the next window in order. All
    callbacks share a transition lock across advances. A provider refresh
    also uses the same authority lock for every still-live future probe.
    """

    def __init__(self, first, following, generation, paused, pending):
        super().__init__(first, next(iter(following)), sum(following.values()), generation, paused)
        self.counts = following
        self.pending = pending
        self.owners = {}

    def prepare(self, batch, udi, limiter, profile, force, recheck, limit, *, incoming=None):
        members = {}
        try:
            rows = list(batch.streams)
            for cid, count in self.counts.items():
                member = self.pending.get(cid)
                if member is None:
                    member = ChannelPair(self.first, cid, count, self.generation, self.paused)
                    if not member.prepare(batch, udi, limiter, profile, force, recheck, limit, collect=True):
                        break
                else:
                    if member.limit != limit or udi.is_channel_active(cid) is not False:
                        return
                    member.validate(batch.service, udi, cid, profile)
                rows.extend(member.following)
                if len({s['id'] for s in rows}) != len(rows) or len({s['url'] for s in rows}) != len(rows):
                    break
                members[cid] = member
            if not members or not self.pending.keys() <= members.keys():
                return
            following = [row for member in members.values() for row in member.following]
            eligible = spare_candidates(udi, limiter, batch.streams, following, rolling=True, continuous=True)
            if not eligible and not self.pending:
                return
            if incoming and incoming.limit != limit:
                return
            self.slots = incoming.handoff.options()['probe_slots'] if incoming else threading.BoundedSemaphore(limit)
            self.authority = incoming.handoff.authority if incoming else threading.RLock()
            self.signal = incoming.handoff.spare_signal if incoming else threading.Event()
            self.plans = {}
            for member in members.values():
                # Retain earlier route bindings, including accounts that
                # no longer qualify for new probes in this admission round.
                offered = {row['id']: row for row in member.spare or ()}
                offered.update((row['id'], row) for row in eligible if row['id'] in member.plans)
                member.spare = list(offered.values())
                member.routes = _route_identity(udi, member.spare)
                self.plans.update(member.plans)
                self.owners.update(dict.fromkeys(member.plans, member))
            names = {aid: (udi.get_m3u_account_by_id(aid) or {}).get('name')
                     for aid in {account_id(row) for row in batch.streams + following}}
            first = udi.get_channel_by_id(self.first)
            follower_rows = [(m.second, m.name, m.following) for m in members.values()]
            self.progress = OverlapProgress(
                self.generation, (self.first, first.get('name'), batch.streams),
                follower_rows[0], names, following=follower_rows[1:],
            )
            self.identities = {self.first: _identity(first, batch.streams)}
            self.profile = _fingerprint(profile)
            self.members = members
            # Loop checks may have closed a worker pool. Keep its verified
            # measurements for takeover but never submit into a closed pool.
            self.spare = [row for row in eligible if not self.owners[row['id']].cancel.withdrawn.is_set()]
        except Exception as exc:
            logger.debug("Skipping optional channel window (%s)", type(exc).__name__)
            return
        if self.paused():
            return
        service = batch.service
        with service.lock:
            state = service.sync_batch_state
            if (service.abort_current_check.is_set() or not state.get('active')
                    or state.get('generation') != self.generation):
                return
            self.started = True
            state['overlap_progress'] = self.progress
            state['in_progress'] = 1 + len(members)
            state['in_progress_streams_count'] = len(batch.streams) + len(following)
            state['queued_streams_count'] = max(
                0, state['total_streams_count'] - state['processed_streams_count'] - state['in_progress_streams_count']
            )

    def _owner(self, sid):
        return self.owners.get(sid, self)

    def _open_handoff(self, options):
        options['probe_slots'] = self.slots
        with options['capacity_transition_lock']:
            for cid, member in self.members.items():
                if member.handoff is None:
                    member.transition_lock = options['capacity_transition_lock']
                    member.handoff = ProbeHandoff(options, member.limit, len(member.following), member.cancel.withdrawn)
                    member.handoff.authority = self.authority
                    member.handoff.spare_signal = self.signal
                    member.results = []
                    member.started = True
                    self.pending[cid] = member
                member.progress = self.progress
                member.handoff.restore_progress(self.progress)
            self.handoff = _Pools(self.members.values(), self.slots)
            claimed = self.handoff.claimed()
            self.spare = [row for row in self.spare if row['id'] not in claimed]

    def refresh_claims(self):
        if not self.started or not self.handoff or self.paused():
            self.close()
            return
        self.cancel.transferred.set()
        self.ahead = 0
        # Keep a contiguous prefix. An empty middle member still carries
        # the worker ledger and authority to the next channel.
        for cid in reversed(tuple(self.pending)):
            member = self.pending[cid]
            member.refresh_claims()
            self.ahead += member.ahead
            if not self.ahead:
                self.pending.pop(cid).handoff.drain(cancel=True)

    def close(self):
        discard_pending(self.pending)
        if self.progress:
            self.progress.close_round()
