"""One optional wave of probes in capacity the current channel cannot use."""

import math
import threading
import time


def source_is_idle(udi, sid):
    """Recheck playback at admission, including playback through another profile."""
    try:
        playing = udi.get_playing_stream_ids()
        return (isinstance(playing, (set, list)) and all(type(i) is int and i > 0 for i in playing)
                and sid not in playing)
    except Exception:
        return False


def confirmed_spare(result):
    """Only reuse a measurement, never a skip, cancellation or worker failure."""
    if not isinstance(result, dict) or any(result.get(key) for key in (
        'cached', 'from_cache', 'provider_limit_skipped', 'preempted', 'aborted',
        'cancelled', 'skipped', 'skipped_reason',
    )):
        return False
    status = result.get('status')
    if status in ('OK', 'Timeout', 'Blank', 'Freeze', 'blank', 'freeze'):
        return True
    if status == 'Error':
        # The analyzer also returns Error with zero elapsed time on internal
        # exceptions. A measured offline source, however, is a real result.
        elapsed = result.get('elapsed_time')
        return type(elapsed) in (float, int) and elapsed > 0 and math.isfinite(elapsed)
    # Older analyzers provide the measurement itself without a status.
    return status is None and all(result.get(field) for field in ('resolution', 'fps', 'bitrate_kbps'))


class SpareProbes:
    """Admission hints only. Real reservations still go through the scheduler.

    State changes and candidate selection share the scheduler's transition
    lock. Only the submitting thread waits here, never a probe worker.
    """

    def __init__(self, primary, candidates, global_limit, stagger_delay, abort_event, cancel,
                 *, available=None, excluded=None, changed=None):
        self._primary = {account: len(streams) for account, streams in primary.items()}
        self._remaining = sum(self._primary.values())
        self._candidates = candidates
        self.total = sum(len(streams) for streams in candidates.values())
        self.completed = 0
        self._limit = global_limit
        self._stagger = stagger_delay
        self._next_start = 0.0
        self._abort = abort_event
        self._cancel = cancel
        self._withdrawn = threading.Event()
        self._active_primary = {}
        self._available = available
        self._excluded = excluded if excluded is not None else set()
        self._continuous = changed is not None
        self._active_spares = 0
        self._budget = {}
        self._admitting = False
        # A previous window may still hold this provider. Its release
        # must wake the current scheduler without polling the inventory.
        self._changed = changed if changed is not None else threading.Event()

    def cancelled(self):
        # A pause can clear again before an interrupted analyzer returns.
        if self._withdrawn.is_set():
            return True
        if ((self._abort is not None and self._abort.is_set())
                or (self._cancel is not None and self._cancel.is_set())):
            self._withdrawn.set()
            self._changed.set()
            return True
        return False

    def primary_started(self, live, account=None):
        live.set()
        self._active_primary[live] = account
        self._started()

    def primary_released(self, live):
        self._active_primary.pop(live, None)
        self._changed.set()

    def carry(self, account, live):
        # A previous window still occupies a worker and a provider login.
        self._remaining += 1
        self._active_primary[live] = account
        self._primary[account] = self._primary.get(account, 0) + 1

    def primary_finished(self, account):
        self._remaining -= 1
        self._primary[account] -= 1
        self._changed.set()

    def _started(self):
        self._next_start = time.monotonic() + self._stagger
        self._changed.set()

    def primary_is_measuring(self):
        return any(live.is_set() for live in self._active_primary)

    def _has_room(self):
        # Even a primary currently waiting for a viewer keeps its global slot.
        return self._remaining + self._active_spares < self._limit and self.primary_is_measuring()

    def _all_reserved(self, account):
        # Never borrow capacity ahead of a queued, waiting or preempted probe.
        return self._primary.get(account, 0) == sum(
            aid == account and live.is_set() for live, aid in self._active_primary.items()
        )

    def _next_account(self):
        if self._continuous:
            # Leave a blocked provider's FIFO intact. When a probe releases its
            # login it wakes this loop, including while A is still measuring.
            # Prefer independent providers before borrowing from an
            # account that could still need a primary bitrate retry.
            for aid in sorted(self._candidates, key=lambda a: bool(self._primary.get(a))):
                if aid in self._excluded or not self._all_reserved(aid):
                    continue
                try:
                    free = self._available(aid)
                except Exception:
                    continue
                if type(free) is int and free > 0:
                    return aid
            return None
        for aid in self._candidates:
            if not self._primary.get(aid):
                return aid
        if self._available is not None:
            for aid in self._candidates:
                if aid in self._excluded or not self._all_reserved(aid):
                    continue
                try:
                    free = self._available(aid)
                except Exception:
                    continue
                if type(free) is int and free > 0:
                    return aid
        return None

    def next_candidate(self, transition_lock):
        """Hand off one candidate, waiting only on admissions or primary work."""
        while True:
            with transition_lock:
                if not self._remaining or not self._candidates or self.cancelled():
                    return None
                self._changed.clear()
                delay = None
                if not self._admitting and self._has_room():
                    account = self._next_account()
                    if account is not None:
                        delay = self._next_start - time.monotonic()
                        if delay <= 0:
                            queue = self._candidates[account]
                            stream = queue.popleft()
                            if not queue:
                                del self._candidates[account]
                            self._admitting = True
                            return stream
            self._changed.wait(delay)

    def can_start(self, account):
        return (not self.cancelled() and self._has_room()
                and (not self._primary.get(account) or (self._available is not None and self._all_reserved(account)))
                and self._budget.get(account, 1) > 0 and time.monotonic() >= self._next_start)

    def try_once(self, account, get_available_slots):
        if not self.can_start(account):
            return False
        if self._continuous:
            free = get_available_slots(account)
            return type(free) is int and free > 0 and self.can_start(account)
        if account not in self._budget:
            self._budget[account] = 0
            free = get_available_slots(account)
            if type(free) is not int or free <= 0:
                # Unknown or unbounded capacity provides no safe finite hint.
                self._candidates.pop(account, None)
                return False
            # Each remaining primary can release one more route later in this
            # same wave. The limiter must independently reserve each slot.
            self._budget[account] = free + self._primary.get(account, 0)
        return self.can_start(account)

    def spare_started(self, account):
        self._admitting = False
        self._active_spares += 1
        if not self._continuous:
            self._budget[account] -= 1
            if not self._budget[account]:
                self._candidates.pop(account, None)
        self._started()

    def spare_finished(self, account, started):
        if started:
            self._active_spares -= 1
            if not self._continuous:
                # The two-channel mode lends each login at most once.
                self._budget[account] = 0
                self._candidates.pop(account, None)
        else:
            self._admitting = False
        self._changed.set()
