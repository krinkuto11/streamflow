"""Read the latest check summaries without fetching report JSON or probing services."""
from datetime import timezone
import threading
import time

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from apps.core.notifications import warnings_history
from apps.database import connection
from apps.database.models import Run
from apps.telemetry.check_results import RUN_TYPES


_lock = threading.Lock()
_cached = None


def _read_checks(db):
    rows = db.query(Run.id, Run.timestamp, Run.run_type, Run.job_outcome).filter(
        Run.run_type.in_(RUN_TYPES),
        Run.job_outcome.in_(("completed", "completed_degraded", "failed", "aborted")),
        Run.timestamp.isnot(None),
    ).order_by(Run.id.desc()).limit(20)
    return tuple(rows)


def _recent_checks():
    # Migrated SQLite tables store job_outcome after the large report fields.
    # Even a scalar projection can follow overflow pages for every check.
    # Detect append and retention changes through the compact timestamp index.
    global _cached
    with _lock, connection.get_session() as db:
        stamp = db.query(func.min(Run.id), func.max(Run.id), func.count(Run.id)).one()
        key = (db.get_bind(), stamp)
        if _cached is not None:
            previous, deadline, rows = _cached
            if key == previous and time.monotonic() < deadline:
                return rows
        rows = _read_checks(db)
        # Also expire after out-of-band edits with unchanged IDs.
        _cached = (key, time.monotonic() + 300, rows)
        return rows


def notification_summary():
    try:
        runs = [
            {"id": row.id, "kind": row.run_type, "outcome": row.job_outcome,
             "at": int(row.timestamp.replace(tzinfo=timezone.utc).timestamp() * 1000)}
            for row in _recent_checks()
        ]
    except (SQLAlchemyError, ValueError, TypeError, OSError, OverflowError):
        # Fail independently of the connection banner. Do not expose exception text.
        runs = None
    return {"runs": runs, "warnings": warnings_history.snapshot()}
