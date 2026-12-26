"""Compact, anonymous counters for the provider view. Raw telemetry still expires after seven days."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite

from apps.database.models import SystemSetting
from apps.telemetry.check_results import CATEGORIES, PROBES, RUN_TYPES, iter_group_results, provider_id

# Fixed positions keep the 30-day records small. Bump the prefix for incompatible changes.
PREFIX = "provider-totals:1:"
RETENTION_DAYS = 30
COLUMNS = ("measured", "working", "failed", "quality", "silence", "blank", "freeze", "unchecked",
           "silence_samples", "blank_samples", "freeze_samples", "wait_ms", "wait_samples", "retries", "retry_samples")


def utc_day(timestamp):
    if timestamp.tzinfo:
        timestamp = timestamp.astimezone(timezone.utc)
    return timestamp.date()


def cutoff(today):
    return PREFIX + (today - timedelta(days=RETENTION_DAYS - 1)).isoformat()


def prune_provider_totals(session, today):
    key = SystemSetting.key
    session.query(SystemSetting).filter(key >= PREFIX, key < cutoff(today)).delete(synchronize_session=False)


def _seconds(value):
    return type(value) in (float, int) and 0 <= value < 10**9 and isfinite(value)


class ProviderTotals:
    def __init__(self):
        self.accounts = defaultdict(Counter)

    def add_group(self, stats, key):
        """Use exactly the dashboard's row selection, skip and detector rules."""
        working = failed = 0
        for row, _, tags, unknown in iter_group_results(stats, key):
            working += int("working" in tags)
            failed += int("failed" in tags)
            counts = self.accounts[str(provider_id(row) or 0)]
            counts.update(tags)
            measured = "unchecked" not in tags
            if measured:
                counts["measured"] += 1
            for probe in PROBES:
                if probe not in unknown:
                    counts[probe + "_samples"] += 1
            report = row.get("provider_check")
            if not isinstance(report, dict):
                continue
            # Admission waits include preemption and unsuccessful attempts. A
            # reused ranking without a new admission contributes no timing.
            wait, extra = report.get("wait_s"), report.get("recheck_wait_s", 0)
            if _seconds(wait) and _seconds(extra) and (not row.get("from_cache") or row.get("provider_limit_skipped")):
                counts["wait_ms"] += round((wait + extra) * 1000)
                counts["wait_samples"] += 1
            retries = report.get("retries")
            if measured and type(retries) is int and 0 <= retries < 10**6:
                counts["retries"] += retries
                counts["retry_samples"] += 1
        return working, failed

    def compact(self):
        return {key: [counts[col] for col in COLUMNS] for key, counts in self.accounts.items()}

    def save(self, session, run):
        if run.run_type not in RUN_TYPES or not self.accounts:
            return
        day = utc_day(run.timestamp)
        if PREFIX + day.isoformat() < cutoff(datetime.now(timezone.utc).date()):
            return
        # The run and its counters commit together. Never persist endpoints,
        # provider names, channel names, per-viewer events or a second raw log.
        key = f"{PREFIX}{day.isoformat()}:{run.id:019d}"
        session.add(SystemSetting(key=key, value=self.compact()))


def read_totals(session, start, end):
    """Bounded primary-key range, streaming rows independently of raw report sizes."""
    key = SystemSetting.key
    rows = (session.query(key, SystemSetting.value)
            .filter(key >= PREFIX + start.isoformat(), key < PREFIX + (end + timedelta(days=1)).isoformat())
            .order_by(key.desc()).yield_per(128))
    for name, values in rows:
        day, run_id = name[len(PREFIX):].split(":")
        yield day, int(run_id), values


def unpack(values):
    if not isinstance(values, list) or len(values) != len(COLUMNS) or any(type(v) is not int or v < 0 for v in values):
        raise ValueError("Invalid provider counters")
    return Counter(dict(zip(COLUMNS, values)))


def metrics(row):
    """Leave missing observations null. A measured zero is a different result."""
    result = {key: row[key] for key in ("measured", *CATEGORIES, "wait_samples", "retry_samples")}
    result["success_rate"] = round(100 * row["working"] / row["measured"], 2) if row["measured"] else None
    result["avg_wait_s"] = round(row["wait_ms"] / row["wait_samples"] / 1000, 3) if row["wait_samples"] else None
    result["retries"] = row["retries"] if row["retry_samples"] else None
    for probe in PROBES:
        result[probe + "_samples"] = row[probe + "_samples"]
        if not result[probe + "_samples"]:
            result[probe] = None
    return result
