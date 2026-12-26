"""On-demand review of seven UTC dates using local, read-only evidence."""
from datetime import datetime, timedelta, timezone
import json

from flask import jsonify
from sqlalchemy import LargeBinary, cast, func

from apps.database.connection import get_session
from apps.database.models import Run, SystemSetting
from apps.telemetry.check_results import RUN_TYPES
from apps.telemetry.provider_totals import read_totals, unpack, utc_day
from apps.telemetry.recommendation_rules import (
    add_account, backups, capacity, long_checks, provider_issue, schedule_overlaps,
)

# Bound the single report decoded for the final channel order and capacity reasons.
MAX_REPORT_BYTES = 32 * 1024 * 1024
MAX_SCHEDULER_BYTES = 8 * 1024 * 1024


def _latest_report(db, run):
    if not run:
        return {}
    raw = db.query(Run.raw_details).filter(
        Run.id == run.id, func.length(cast(Run.raw_details, LargeBinary)) <= MAX_REPORT_BYTES,
    ).scalar()
    try:
        report = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        return {}
    return report if isinstance(report, dict) else {}


def _schedules(db, start, now):
    rows = db.query(SystemSetting.key, SystemSetting.value).filter(
        SystemSetting.key.in_(("automation_state", "streamflow_run_snapshots")),
        func.length(cast(SystemSetting.value, LargeBinary)) <= MAX_SCHEDULER_BYTES,
    ).all()
    settings = dict(rows)
    snapshots = settings.get("streamflow_run_snapshots")
    state = settings.get("automation_state")
    history = state.get("period_skip_history") if isinstance(state, dict) else None
    return schedule_overlaps(snapshots if isinstance(snapshots, list) else [],
                             history if isinstance(history, dict) else {}, start, now)


def recommendations_report(db, now):
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    # Omit partial, cancelled and degraded jobs. Read only scalar columns here.
    runs = db.query(Run.id, Run.run_type, Run.timestamp, Run.duration_seconds).filter(
        Run.timestamp >= start.replace(tzinfo=None), Run.timestamp <= now.replace(tzinfo=None),
        Run.run_type.in_(RUN_TYPES), Run.job_outcome == "completed",
    ).order_by(Run.timestamp.desc(), Run.id.desc())
    by_id = {run.id: run for run in runs}
    accounts = {}
    measured = set()
    for day, rid, values in read_totals(db, start.date(), now.date()):
        if rid not in by_id or utc_day(by_id[rid].timestamp).isoformat() != day:
            continue
        for key, raw in values.items():
            counts = unpack(raw)
            if counts["measured"]:
                measured.add(rid)
            add_account(accounts, key, counts)

    full = [run for run in by_id.values() if run.id in measured and run.run_type == "automation_run"]
    latest = full[0] if full else None
    report = _latest_report(db, latest)
    return dict(
        from_day=start.date().isoformat(), to_day=now.date().isoformat(), generated_at=now.isoformat(),
        checks=len(measured), full_checks=len(full), report_unavailable=bool(latest and not report),
        items=[
            capacity(latest.id if latest else None, report),
            provider_issue(accounts, "failed", "measured", 20),
            provider_issue(accounts, "blank", "blank_samples", 10),
            long_checks(full),
            _schedules(db, start, now),
            backups(latest, report),
        ],
    )


def recommendations_response():
    try:
        with get_session() as db:
            report = recommendations_report(db, datetime.now(timezone.utc))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return jsonify(error="Saved observations could not be read."), 422
    response = jsonify(report)
    response.headers["Cache-Control"] = "no-store"
    return response
