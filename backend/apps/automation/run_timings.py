"""Aggregate only fresh, numeric scheduler evidence from this automation cycle."""
from collections import Counter, defaultdict
from math import ceil, isfinite
from statistics import median


def number(value):
    return value if type(value) in (float, int) and isfinite(value) and value >= 0 else None


def distribution(values):
    samples = sorted(values)
    return {
        'count': len(samples),
        'median': round(median(samples), 3),
        'p95': round(samples[ceil(len(samples) * .95) - 1], 3),
        'max': round(samples[-1], 3),
    }


def skipped_count(result):
    planned = number(result.get('planned_skipped_count'))
    if planned is not None:
        return planned
    return len(result.get('skipped_streams') or []) + sum(
        bool(row.get('provider_limit_skipped')) for row in result.get('checked_streams') or []
    )


def _rows(result):
    for item in result.get('checked_streams') or []:
        if not item.get('from_cache') or item.get('provider_limit_skipped'):
            yield item.get('provider_check'), bool(item.get('provider_limit_skipped'))
    for item in result.get('skipped_streams') or []:
        yield item.get('provider_check'), True
    for report in result.get('filtered_provider_checks') or []:
        yield report, False


class RunTimings:
    """One sample per stream, including its optional bitrate recheck."""

    def __init__(self):
        self._phases = defaultdict(list)
        self._reasons = Counter()
        self._accounts = defaultdict(list)
        self._channels = {}
        self._counts = Counter(measured=0, skipped=0, retries=0, preemptions=0)

    def add_channel(self, channel_id, result):
        peak = number(result.get('peak_probe_slots'))
        if peak is not None:
            self._counts['peak_per_channel'] = max(self._counts['peak_per_channel'], peak)
        for field in ('overlap_admissions', 'overlap_pairs', 'overlap_streams'):
            value = number(result.get(field))
            if value is not None:
                self._counts[field] += value
        for field in ('planned_streams_count', 'retained_streams_count'):
            value = number(result.get(field))
            if value is not None:
                self._counts[field] += value
                self._counts[field + '_channels'] += 1
        self._counts['channels'] += 1
        self._counts['skipped'] += skipped_count(result)
        for report, skipped in _rows(result):
            if not isinstance(report, dict):
                continue
            if not skipped and number(report.get('analysis_s')) is not None:
                self._counts['measured'] += 1
            for key, extra in [('queue_s', 'recheck_queue_s'), ('wait_s', 'recheck_wait_s'),
                               ('analysis_s', 'recheck_s'), ('preempted_s', 'recheck_preempted_s')]:
                value = number(report.get(key))
                if value is None:
                    continue
                total = value + (number(report.get(extra)) or 0)
                self._phases[key].append(total)
                if key == 'wait_s':
                    account = report.get('account_id')
                    if type(account) is int and account > 0:
                        self._accounts[account].append(total)
                    self._channels[channel_id] = max(total, self._channels.get(channel_id, 0))

            for key in ('preemptions', 'retries', 'recheck_preemptions'):
                self._counts['retries' if key == 'retries' else 'preemptions'] += number(report.get(key)) or 0
            for prefix in ('', 'recheck_'):
                reasons = report.get(prefix + 'wait_reasons_s')
                if not isinstance(reasons, dict):
                    continue
                for reason, value in reasons.items():
                    if reason in {
                        'checking_capacity', 'global_worker_limit', 'active_viewers', 'shadow_watchers',
                        'provider_capacity', 'viewer_preempted', 'provider_usage_unavailable',
                        'provider_profile_not_allowed', 'provider_permissions_unverified',
                    } and number(value) is not None:
                        self._reasons[reason] += value

    def summary(self):
        if not self._phases and not self._counts['skipped'] and 'planned_streams_count' not in self._counts:
            return None
        return {
            'counts': dict(self._counts),
            'phases': {k: distribution(v) for k, v in self._phases.items()},
            'wait_reasons_s': {k: round(v, 3) for k, v in self._reasons.most_common()},
            'wait_by_account': {str(k): distribution(v) for k, v in self._accounts.items()},
            'longest_waits': [
                {'channel_id': channel, 'seconds': round(seconds, 3)}
                for channel, seconds in sorted(self._channels.items(), key=lambda row: -row[1])[:5]
            ],
        }
