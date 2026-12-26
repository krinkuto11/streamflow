"""Read the compact provider index. A legacy log is decoded only for an explicitly selected run."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone

from flask import jsonify

from apps.database.connection import get_session
from apps.database.models import Run
from apps.telemetry.check_results import CATEGORIES, RUN_TYPES, iter_result_groups
from apps.telemetry.provider_totals import (
    RETENTION_DAYS, ProviderTotals, metrics, read_totals, unpack, utc_day,
)

PAGE_SIZE = 30


def _positive_id(value):
    if value is None:
        return None
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError
    return value


def _filters(args, today):
    days = _positive_id(args.get("days", 7))
    first = _positive_id(args.get("provider_id"))
    second = _positive_id(args.get("compare_id"))
    issue = args.get("issue")
    selected = args.get("date")
    page = _positive_id(args.get("page", 1))
    if days not in (7, RETENTION_DAYS) or page > 1000000 or issue and issue not in CATEGORIES:
        raise ValueError
    if second and (not first or first == second):
        raise ValueError
    start = today - timedelta(days=days - 1)
    if selected and not (start <= date.fromisoformat(selected) <= today and len(selected) == 10):
        raise ValueError
    return dict(days=days, start=start, selected=selected, issue=issue, page=page,
                providers={pid for pid in (first, second) if pid}, run_id=_positive_id(args.get("run_id")))


def _names():
    """Only the current local inventory supplies labels. A name never binds a measurement."""
    from apps.udi import get_udi_manager
    try:
        udi = get_udi_manager()
        if udi and udi.is_initialized():
            return {str(row["id"]): row["name"][:160] for row in udi.get_m3u_accounts()
                    if isinstance(row.get("name"), str) and "://" not in row["name"]}
    except (AttributeError, RuntimeError, TypeError, KeyError):
        pass
    return {}


def _records(session, start, today, selected_run, recent):
    for day, run_id, values in read_totals(session, start, today):
        if not selected_run or (selected_run == run_id and (
                run_id not in recent or utc_day(recent[run_id]).isoformat() == day)):
            yield day, run_id, values
            if selected_run:
                return
    if selected_run in recent:
        totals = ProviderTotals()
        for _, stats, key in iter_result_groups(session.get(Run, selected_run)):
            totals.add_group(stats, key)
        yield utc_day(recent[selected_run]).isoformat(), selected_run, totals.compact()


def _summary(daily, since):
    total = Counter()
    observed = measured = 0
    for day, counts in daily.items():
        if day >= since:
            total.update(counts)
            observed += 1
            measured += int(counts["measured"] > 0)
    return {**metrics(total), "observed_days": observed, "measured_days": measured}


def provider_report(session, today, names, *, days, start, selected, issue, page, providers, run_id):
    earliest = today - timedelta(days=RETENTION_DAYS - 1)
    recent = dict(session.query(Run.id, Run.timestamp).filter(
        Run.run_type.in_(RUN_TYPES), Run.timestamp >= datetime.combine(earliest, time.min),
        Run.timestamp < datetime.combine(today + timedelta(days=1), time.min),
    ).all())
    indexed, covered = set(), set()
    daily = defaultdict(lambda: defaultdict(Counter))
    runs, matches, missing_ids = [], 0, 0
    for day, rid, values in _records(session, earliest, today, run_id, recent):
        retained = rid in recent and utc_day(recent[rid]).isoformat() == day
        if retained:
            indexed.add(rid)
        in_range = day >= start.isoformat()
        if in_range:
            covered.add(day)
        for key, raw in values.items():
            counts = unpack(raw)
            if key == "0":
                if in_range:
                    missing_ids += counts["measured"] + counts["unchecked"]
                continue
            pid = _positive_id(key)
            daily[pid][day].update(counts)
            if (not in_range or (providers and pid not in providers)
                    or (selected and selected != day) or (issue and not counts[issue])):
                continue
            matches += 1
            if (page - 1) * PAGE_SIZE < matches <= page * PAGE_SIZE:
                runs.append(dict(run_id=rid, provider_id=pid, day=day, retained=retained, **metrics(counts)))
    periods = {str(n): (today - timedelta(days=n - 1)).isoformat() for n in (7, RETENTION_DAYS)}
    result = []
    for pid, timeline in sorted(daily.items()):
        result.append(dict(
            id=pid, name=names.get(str(pid)),
            periods={period: _summary(timeline, since) for period, since in periods.items()},
            trend=[dict(day=day, **metrics(counts)) for day, counts in sorted(timeline.items())
                   if day >= start.isoformat() and (not providers or pid in providers)],
        ))
    unindexed = [rid for rid, instant in recent.items() if not run_id and rid not in indexed and utc_day(instant) >= start]
    return dict(days=days, from_day=start.isoformat(), to_day=today.isoformat(), providers=result,
                observed_days=len(covered), unassigned=missing_ids, runs=runs, page=page, page_size=PAGE_SIZE,
                matches=matches, latest_unindexed=max(unindexed, default=None))


def provider_analytics_response(*, args):
    today = datetime.now(timezone.utc).date()
    try:
        options = _filters(args, today)
    except (ValueError, TypeError):
        return jsonify(error="Invalid provider, run, date or measurement filter."), 400
    try:
        with get_session() as session:
            return jsonify(provider_report(session, today, _names(), **options))
    except (ValueError, TypeError, AttributeError, KeyError):
        return jsonify(error="Provider measurements unavailable. Retry with a different period."), 422
