"""Per-probe wait accounting and notification of local slot releases."""

import threading
import time
from collections import defaultdict


_POLL_SECONDS = 0.5
_INTERNAL = frozenset({"checking_capacity", "global_worker_limit"})
_EXTERNAL = frozenset({
    "active_viewers", "shadow_watchers", "viewer_preempted",
    "provider_capacity", "provider_usage_unavailable",
    "provider_profile_not_allowed", "provider_permissions_unverified",
})


def is_internal_capacity_wait(reason):
    """Only our own reservations may outlive the external wait budget."""
    return reason in _INTERNAL


class SlotSignal:
    """Wake a waiter on release, even if release raced the failed reservation."""

    def __init__(self):
        self._changed = threading.Condition()
        self._generation = 0

    def snapshot(self):
        with self._changed:
            return self._generation

    def release(self):
        with self._changed:
            self._generation += 1
            self._changed.notify()

    def wait(self, generation):
        # A concurrent channel, reconfiguration or cancellation can also
        # change eligibility without signalling this batch.
        with self._changed:
            self._changed.wait_for(lambda: self._generation != generation, _POLL_SECONDS)


class ProbeAdmission:
    """One external wait budget per stream, including retries after preemption."""

    def __init__(self, submitted_at, timeout):
        self._since = time.monotonic()
        self._queue = self._since - submitted_at
        self._timeout = timeout
        self._reasons = defaultdict(float)
        self._probing = False
        self.wait_seconds = 0.0
        self.external_seconds = 0.0
        self.preemptions = 0
        self._interrupted = 0.0

    def start_probe(self):
        now = time.monotonic()
        self.wait_seconds += now - self._since
        self._since = now
        self._probing = True

    def interrupted(self):
        now = time.monotonic()
        self._interrupted += now - self._since
        self.preemptions += 1
        self._since = now
        self._probing = False
        return now

    def wait_for_retry(self, reason, attempt_started, signals):
        """Count the failed admission and delay against the same reason."""
        if is_internal_capacity_wait(reason):
            signal, generation = signals[reason]
            signal.wait(generation)
            self._reasons[reason] += time.monotonic() - attempt_started
            return True

        # All other occupancy is external, including an active upstream
        # with an empty client list. Never put free-form status text in logs
        # or run telemetry. Retry an idle sibling immediately once, then
        # pace repeated preemptions even when admission always succeeds.
        if reason not in _EXTERNAL:
            reason = "provider_capacity"
        delay = 0 if reason == "viewer_preempted" and self.preemptions == 1 else _POLL_SECONDS
        if self._timeout is not None:
            remaining = self._timeout - self.external_seconds - (time.monotonic() - attempt_started)
            delay = min(delay, remaining)
        if delay > 0:
            time.sleep(delay)
        elapsed = time.monotonic() - attempt_started
        self._reasons[reason] += elapsed
        self.external_seconds += elapsed
        return self._timeout is None or self.external_seconds < self._timeout

    def finish(self, account_id):
        if not self._probing:
            self.wait_seconds += time.monotonic() - self._since
        fields = {
            "queue_s": round(self._queue, 3),
            "wait_s": round(self.wait_seconds, 3),
            "wait_reasons_s": {k: round(v, 3) for k, v in self._reasons.items()},
            "preemptions": self.preemptions,
            "preempted_s": round(self._interrupted, 3),
        }
        if account_id is not None:
            fields["account_id"] = account_id
        return fields
