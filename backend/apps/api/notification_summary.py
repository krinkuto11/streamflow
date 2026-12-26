"""Read the latest check summaries without fetching report JSON or probing services."""
from datetime import timezone

from sqlalchemy.exc import SQLAlchemyError

from apps.core.notifications import warnings_history
from apps.database import connection
from apps.database.models import Run
from apps.telemetry.check_results import RUN_TYPES


def notification_summary():
    try:
        with connection.get_session() as db:
            rows = db.query(Run.id, Run.timestamp, Run.run_type, Run.job_outcome).filter(
                Run.run_type.in_(RUN_TYPES),
                Run.job_outcome.in_(("completed", "completed_degraded", "failed", "aborted")),
                Run.timestamp.isnot(None),
            ).order_by(Run.id.desc()).limit(20)
            runs = [
                {"id": row.id, "kind": row.run_type, "outcome": row.job_outcome,
                 "at": int(row.timestamp.replace(tzinfo=timezone.utc).timestamp() * 1000)}
                for row in rows
            ]
    except (SQLAlchemyError, ValueError, TypeError, OSError, OverflowError):
        # Fail independently of the connection banner. Do not expose exception text.
        runs = None
    return {"runs": runs, "warnings": warnings_history.snapshot()}
