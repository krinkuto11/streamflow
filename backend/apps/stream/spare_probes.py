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

    def __init__(self, primary, candidates, global_limit, stagger_delay, abort_event, cancel):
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
        self._active_primary = set()
        self._active_spares = 0
        self._budget = {}
        self._admitting = False
        self._changed = threading.Event()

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

    def primary_started(self, live):
        live.set()
        self._active_primary.add(live)
        self._started()

    def primary_released(self, live):
        self._active_primary.discard(live)
        self._changed.set()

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

    def next_candidate(self, transition_lock):
        """Hand off one candidate, waiting only on admissions or primary work."""
        while True:
            with transition_lock:
                if not self._remaining or not self._candidates or self.cancelled():
                    return None
                self._changed.clear()
                delay = None
                if not self._admitting and self._has_room():
                    account = next((key for key in self._candidates if not self._primary.get(key)), None)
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
        return (not self.cancelled() and self._has_room() and not self._primary.get(account)
                and self._budget.get(account, 1) > 0 and time.monotonic() >= self._next_start)

    def try_once(self, account, get_available_slots):
        if not self.can_start(account):
            return False
        if account not in self._budget:
            self._budget[account] = 0
            free = get_available_slots(account)
            if type(free) is not int or free <= 0:
                # Unknown or unbounded capacity provides no safe finite hint.
                self._candidates.pop(account, None)
                return False
            self._budget[account] = free
        return self.can_start(account)

    def spare_started(self, account):
        self._admitting = False
        self._active_spares += 1
        self._budget[account] -= 1
        if not self._budget[account]:
            self._candidates.pop(account, None)
        self._started()

    def spare_finished(self, account, started):
        if started:
            self._active_spares -= 1
            # Close the wave before a released login can be reused.
            self._budget[account] = 0
            self._candidates.pop(account, None)
        else:
            self._admitting = False
        self._changed.set()
