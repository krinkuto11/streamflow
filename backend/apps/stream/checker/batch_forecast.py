"""Batch-local remaining work and a bounded history of comparable completed runs."""

import hashlib
import json
import math
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from apps.core.channel_overlap import DEFAULT_OVERLAP_LIMIT, effective_overlap_limit


def wait_reasons(progress):
    """Only live deferrals count. Terminal rows can still carry the last reason."""
    reasons = set()
    if isinstance(progress, dict) and not progress.get('stale'):
        for row in progress.get('streams_detail') or ():
            if not isinstance(row, dict) or row.get('status') != 'waiting_provider_limit':
                continue
            reason = row.get('reason_detail')
            if reason == 'global_worker_limit':
                reasons.add('global_limit')
            elif reason in ('active_viewers', 'viewer_preempted', 'stream_in_use', 'shadow_watchers'):
                reasons.add('viewers')
            elif reason in ('checking_capacity', 'provider_capacity', 'profile_capacity', 'timeout'):
                reasons.add('provider_capacity')
    return reasons


@dataclass(frozen=True)
class Pace:
    seconds: float
    deviation: float = 0.0
    samples: int = 1

    def observe(self, seconds):
        # A timeout affects the range immediately, but doesn't reset the pace.
        weight = max(0.20, 1 / (self.samples + 1))
        delta = seconds - self.seconds
        return Pace(self.seconds + weight * delta,
                    self.deviation + weight * (abs(delta) - self.deviation),
                    self.samples + 1)


def window(seconds, confidence='low', spread=0.5):
    if seconds <= 0:
        return None
    return {
        'min_seconds': max(0, math.floor(seconds * (1 - spread))),
        'max_seconds': math.ceil(seconds * (1 + spread)),
        'confidence': confidence,
    }


class BatchForecast:
    """Access under the checker lock. Never retain stream or channel identities."""

    def __init__(self, work, config, history, *, mode, force, overlap, channel_overlap_limit=DEFAULT_OVERLAP_LIMIT):
        self.pending = Counter(work)
        self.local = {}
        self.rate = None
        self.started = None
        self.scope = hashlib.sha256(json.dumps([
            mode, force, effective_overlap_limit(overlap, channel_overlap_limit), config.get('stream_analysis', {}),
            config.get('concurrent_streams', {}), config.get('concurrent_streams.enabled', True),
        ], sort_keys=True, default=str).encode()).digest()
        limit = config.get('concurrent_streams.global_limit', 10)
        self.slots = limit if (type(limit) is int and limit > 0
                               and config.get('concurrent_streams.enabled', True)) else 1
        now = time.monotonic()
        self.prior = {key: pace for (scope, key), (stamp, pace) in history.items()
                      if scope == self.scope and 0 <= now - stamp < 86400}

    def _units(self, key):
        return max(1, math.ceil(key[1] / self.slots))

    def begin(self, started):
        self.started = started

    def finish(self, key, seconds):
        self.started = None
        self.pending[key] -= 1
        if not self.pending[key]:
            del self.pending[key]
        if not seconds or seconds <= 0 or not math.isfinite(seconds):
            return
        sample = self.local.get(key)
        self.local[key] = sample.observe(seconds) if sample else Pace(seconds)
        unit = seconds / self._units(key)
        self.rate = self.rate.observe(unit) if self.rate else Pace(unit)

    def remember(self, history):
        """Only fully completed runs seed a future run. Keep at most 128 groups."""
        history = OrderedDict(history)
        if not self.pending:
            for key, sample in self.local.items():
                index = (self.scope, key)
                previous = self.prior.get(key)
                pace = previous.observe(sample.seconds) if previous else sample
                history[index] = (time.monotonic(), pace)
                history.move_to_end(index)
                if len(history) > 128:
                    history.popitem(last=False)
        return history

    def estimate(self, queue):
        """Prefer the same profile and stream count, then current observed throughput."""
        channels = sum(self.pending.values())
        if not channels or not (self.rate or self.prior):
            return
        baseline = queue['eta_seconds'] / channels
        seconds = deviation = matched = 0
        # A fast, frequently checked profile cannot supply evidence for a
        # different profile still waiting in this batch. Use the least sampled
        # and most variable remaining groups when choosing the range.
        fewest_samples = math.inf
        widest_error = 0
        for key, count in self.pending.items():
            current, prior = self.local.get(key), self.prior.get(key)
            if current and prior:
                # Fade the previous run as current measurements arrive.
                weight = 1 / (current.samples + 1)
                duration = current.seconds + weight * (prior.seconds - current.seconds)
                error = max(current.deviation, weight * abs(prior.seconds - current.seconds))
            elif current or prior:
                duration, error = (current or prior).seconds, (current or prior).deviation
            elif self.rate:
                duration = self.rate.seconds * self._units(key)
                error = max(self.rate.deviation * self._units(key), 0.4 * duration)
            else:
                duration, error = baseline, baseline * 0.5
            seconds += duration * count
            deviation += error * count
            fewest_samples = min(fewest_samples, current.samples if current else 0)
            widest_error = max(widest_error, error / duration if duration > 0 else 1)
            if current or prior:
                matched += count
        if not matched and not self.rate:
            return
        elapsed = max(0, time.monotonic() - self.started) if self.started is not None else 0
        # An overdue active channel cannot consume the estimate for queued work.
        seconds -= min(elapsed, 0.9 * seconds / channels)
        relative = max(widest_error, deviation / max(1, seconds))
        if queue['wait_reasons'] or fewest_samples < 3 or relative > 0.4:
            confidence, spread = 'low', 0.5
        elif fewest_samples >= 8 and relative < 0.15:
            confidence, spread = 'high', 0.15
        else:
            confidence, spread = 'medium', 0.3
        seconds = max(1, round(seconds))
        queue.update(eta_seconds=seconds, eta_basis='channel', eta_basis_detail='smoothed_channel',
                     eta_window=window(seconds, confidence, min(0.9, max(spread, relative))))
