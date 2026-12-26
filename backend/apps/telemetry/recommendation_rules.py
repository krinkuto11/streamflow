"""Transparent review rules over saved observations. No changes to checker policy."""

from collections import Counter
from datetime import datetime, timezone
from math import isfinite

from apps.telemetry.check_results import iter_group_results, iter_result_groups

MIN_SAMPLES = 10
MIN_RUNS = 2
WAIT_SECONDS = 10
LONG_SECONDS = 2 * 3600
MAX_EXAMPLES = 100


def _id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) < 17:
        value = int(value)
    return value if type(value) is int and 0 < value < 2**53 else None


def _number(value):
    return value if type(value) in (float, int) and 0 <= value < 10**12 and isfinite(value) else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _result(kind, threshold, sample, enough, examples, **context):
    return dict(kind=kind, threshold=threshold, sample=sample,
                status="review" if examples else "clear" if enough else "insufficient",
                examples=examples[:MAX_EXAMPLES], matches=len(examples), **context)


def add_account(accounts, key, counts):
    pid = _id(key)
    if not pid:
        return
    total = accounts.setdefault(pid, Counter())
    for name in ("failed", "measured", "blank", "blank_samples"):
        total[name] += counts[name]
        total[name + "_runs"] += int(counts[name] > 0)


def provider_issue(accounts, issue, denominator, percent):
    """The detector needs its own denominator. Missing tests are never successes."""
    enough = samples = 0
    examples = []
    for pid, row in accounts.items():
        size = row[denominator]
        samples += size
        if size < MIN_SAMPLES or row[denominator + "_runs"] < MIN_RUNS:
            continue
        enough += 1
        affected = row[issue + "_runs"]
        if affected >= MIN_RUNS and 100 * row[issue] >= percent * size:
            examples.append(dict(provider_id=pid, hits=row[issue], samples=size, affected_runs=affected))
    examples.sort(key=lambda row: (-row["hits"], row["provider_id"]))
    unit = "verified black screen tests" if issue == "blank" else "measured assignments"
    threshold = (f"At least {percent}% affected across {MIN_SAMPLES} or more {unit} per account, "
                 f"with findings in at least {MIN_RUNS} checks.")
    sample = (f"{samples} {unit} across {len(accounts)} accounts. "
              f"{enough} accounts have enough samples in at least {MIN_RUNS} checks.")
    return _result(issue, threshold, sample, enough, examples)


def long_checks(runs):
    durations = [(r.id, seconds) for r in runs if (seconds := _number(r.duration_seconds))]
    examples = [dict(run_id=rid, seconds=seconds) for rid, seconds in durations if seconds >= LONG_SECONDS]
    return _result("duration", f"A completed Full Check took at least {LONG_SECONDS // 3600} hours.",
                   f"{len(durations)} of {len(runs)} measured Full Checks recorded a duration.",
                   durations, examples)


def capacity(run_id, report):
    """Wait totals overlap. Only attribute waits to their recorded reason."""
    threshold = (f"At least {WAIT_SECONDS} seconds of capacity wait per sample on average "
                 f"over {MIN_SAMPLES} or more waits, including zero waits.")
    timing = _mapping(report.get("check_timings"))
    waits = _mapping(_mapping(timing.get("phases")).get("wait_s"))
    count = _id(waits.get("count"))
    reasons = timing.get("wait_reasons_s")
    if (not count or not isinstance(reasons, dict)
            or (not reasons and _number(waits.get("max")) != 0)
            or any(_number(value) is None for value in reasons.values())):
        return _result("capacity", threshold, "No usable wait breakdown in the latest measured Full Check.",
                       False, [], run_id=run_id)
    waits_by_limit = {
        "provider": reasons.get("provider_capacity", 0),
        "checker": reasons.get("checking_capacity", 0),
        "global": reasons.get("global_worker_limit", 0),
    }
    seconds = sum(waits_by_limit.values())
    enough = count >= MIN_SAMPLES
    sample = (f"{count} waits in the latest measured Full Check. "
              f"Account slots in use by checks {waits_by_limit['checker']:g} s, "
              f"provider capacity {waits_by_limit['provider']:g} s, "
              f"global worker limit {waits_by_limit['global']:g} s. "
              f"Combined average {seconds / count:.2f} s per sample. Viewer waits are excluded.")
    hits = []
    if enough and seconds >= WAIT_SECONDS * count:
        hits.append({"limit": max(waits_by_limit, key=waits_by_limit.get)})
    return _result("capacity", threshold, sample, enough, hits, run_id=run_id)


def _backup_status(stats, key):
    """Absence of a measurement never proves that an alternative failed."""
    inputs = stats.get("score_inputs") if isinstance(stats, dict) else None
    if not isinstance(inputs, dict) or inputs.get("targeted") is not False:
        return None
    order = inputs.get("order")
    if not isinstance(order, list) or not order:
        return None
    selected = set(map(_id, order))
    if None in selected or len(selected) != len(order):
        return None
    if len(selected) == 1:
        return "single"
    working, failed = set(), set()
    for _, sid, tags, _ in iter_group_results(stats, key):
        sid = _id(sid)
        if sid in selected:
            if "working" in tags:
                working.add(sid)
            elif "failed" in tags:
                failed.add(sid)
    if len(working) >= 2:
        return "covered"
    if (working | failed) == selected:
        return "failed_alternatives" if working else "no_working"
    return None


def backups(run, report):
    channels, orders = set(), {}
    if run:
        for channel, stats, key in iter_result_groups(run, details=report):
            cid = _id(channel.get("channel_id"))
            if cid is None:
                continue
            if cid in channels:
                orders.pop(cid, None)
            elif status := _backup_status(stats, key):
                orders[cid] = status
            channels.add(cid)
    examples = [dict(channel_id=cid, reason=orders[cid]) for cid in sorted(orders) if orders[cid] != "covered"]
    return _result("backup", "Only one source selected, or at most one working source with all others confirmed failed.",
                   f"{len(orders)} of {len(channels)} channels in the latest measured Full Check "
                   "have enough evidence. Targeted checks are excluded.",
                   orders, examples, run_id=run.id if run else None)


def _recent(value, start, now):
    # The scheduler writes local wall times. Convert them before comparing UTC dates.
    if not isinstance(value, str):
        return False
    try:
        return start <= datetime.fromisoformat(value).astimezone(timezone.utc) <= now
    except (OSError, OverflowError, ValueError):
        return False


def schedule_overlaps(snapshots, history, start, now):
    """Require evidence of simultaneous due periods, including policy deferrals."""
    counts = Counter()
    seen = set()
    grouped = 0
    for snapshot in snapshots:
        if (not isinstance(snapshot, dict) or snapshot.get("start_source") != "scheduler"
                or snapshot.get("forced") or snapshot.get("snapshot_truncated")
                or not _recent(snapshot.get("started_at"), start, now)):
            continue
        run_id = snapshot.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id in seen:
            continue
        profiles = snapshot.get("effective_profiles")
        if not isinstance(profiles, list):
            continue
        periods = {_id(p.get("period_id")) for p in profiles if isinstance(p, dict)} - {None}
        if periods:
            seen.add(run_id)
        if len(periods) > 1:
            grouped += 1
            counts.update(periods)
    deferred = 0
    for key, records in history.items():
        pid = _id(key)
        if not pid or not isinstance(records, list):
            continue
        for row in records:
            if (isinstance(row, dict) and row.get("reason") in ("global_catch_up_cap", "run_all_due_disabled")
                    and _recent(row.get("skipped_at"), start, now)):
                deferred += 1
                counts[pid] += 1
    examples = [dict(period_id=pid, events=hits) for pid, hits in counts.most_common()]
    return _result("schedules", "Multiple periods due in a scheduler pass or a period deferred by the due-period policy.",
                   f"{grouped} of {len(seen)} retained scheduler snapshots grouped multiple periods. "
                   f"{deferred} deferrals recorded. Manual starts are excluded.",
                   seen, examples)
