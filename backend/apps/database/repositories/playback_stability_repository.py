"""Bounded playback history in the existing persisted SQLite database."""

import threading
import time

from sqlalchemy import func, literal, select
from apps.database.connection import get_session
from apps.database.models import PlaybackObservation

MIN_OBSERVED_SECONDS = 600
MIN_SAMPLES = 60
STATUS_CACHE_SECONDS = 5


class PlaybackStabilityRepository:
    def __init__(self):
        self._status_lock = threading.Lock()
        self._status_cache = None

    def save(self, checkpoints, cutoff=None):
        if not checkpoints and cutoff is None:
            return
        with get_session() as session:
            if cutoff is not None:
                expired = session.query(PlaybackObservation).filter(PlaybackObservation.last_seen < cutoff)
                if not checkpoints and expired.first() is None:
                    return
                expired.delete(synchronize_session=False)
            for values in checkpoints:
                session.merge(PlaybackObservation(**values))
            session.commit()
        with self._status_lock:
            self._status_cache = None

    def summaries(self, cutoff, stream_ids=None, aggregate_streams=False):
        # Channel scoring always reads the requested sources directly.
        if stream_ids is not None or not aggregate_streams:
            return self._query(cutoff, stream_ids, aggregate_streams)[0]

        # Coalesce simultaneous status requests. An individual checkpoint can
        # expire before its aggregate's last_seen, so track the earliest one.
        with self._status_lock:
            now = time.monotonic()
            if self._status_cache is not None:
                lower, upper, deadline, rows = self._status_cache
                if lower <= cutoff <= upper and now < deadline:
                    return [row.copy() for row in rows]
            rows, earliest = self._query(cutoff, None, True)
            rows.sort(key=lambda row: row['last_seen'], reverse=True)
            self._status_cache = (cutoff, earliest, now + STATUS_CACHE_SECONDS, rows)
            return [row.copy() for row in rows]

    def _query(self, cutoff, stream_ids, aggregate_streams):
        m = PlaybackObservation
        with get_session() as session:
            query = session.query(
                literal(None) if aggregate_streams else m.channel_id, m.stream_id, m.source_fingerprint,
                func.sum(m.observed_seconds), func.sum(m.stalled_seconds),
                func.sum(m.samples), func.sum(m.stalls), func.sum(m.failovers), func.max(m.last_seen).label('last_seen'),
                func.min(m.last_seen),
            ).filter(m.last_seen >= cutoff)
            if stream_ids is not None:
                query = query.filter(m.stream_id.in_(stream_ids))
            groups = [m.stream_id, m.source_fingerprint]
            if not aggregate_streams:
                groups.insert(0, m.channel_id)
            query = query.group_by(*groups)
            if aggregate_streams and stream_ids is None:
                # The same source can play on overlapping channels. Resolve the
                # start of the most recently observed playback, breaking a poll
                # tie by latest start. Keep this inside the cached history query,
                # off the scoring path, and outside the sums to avoid double counting.
                totals = query.subquery()
                start = select(func.max(m.started_at)).where(
                    m.last_seen == totals.c.last_seen,
                    m.stream_id == totals.c.stream_id,
                    m.source_fingerprint == totals.c.source_fingerprint,
                ).correlate(totals).scalar_subquery()
                query = session.query(totals, start)
            else:
                query = query.add_columns(literal(None))
            rows = query.all()
        result = []
        earliest = float('inf')
        for cid, sid, fingerprint, observed, stalled, samples, stalls, failovers, last_seen, first_seen, started_at in rows:
            earliest = min(earliest, first_seen)
            eligible = observed >= MIN_OBSERVED_SECONDS and samples >= MIN_SAMPLES
            stability = max(0, 1 - stalled / observed) / (1 + failovers * 3600 / observed) if eligible else None
            result.append({'channel_id': cid, 'stream_id': sid, 'source_fingerprint': fingerprint,
                           'observed_seconds': round(observed, 1), 'stalled_seconds': round(stalled, 1),
                           'samples': samples, 'stalls': stalls, 'failovers': failovers,
                           'last_seen': last_seen, 'started_at': started_at, 'score': stability, 'eligible': eligible})
        return result, earliest
