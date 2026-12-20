"""Guarded bulk removals for the SQL dead stream tracker."""

from sqlalchemy import String, bindparam, cast, select

from apps.database.models import DeadStream


_table = DeadStream.__table__
_columns = _table.c
# Compare the timestamp exactly as persisted, including older SQLite rows
# that omit fractional seconds. The other fields may also be NULL.
_snapshot = select(
    _columns.url.label('old_url'),
    _columns.stream_id.label('old_stream_id'),
    _columns.stream_name.label('old_stream_name'),
    _columns.channel_id.label('old_channel_id'),
    _columns.reason.label('old_reason'),
    cast(_columns.marked_dead_at, String).label('old_marked_at'),
)
_remove = _table.delete().where(
    _columns.url == bindparam('old_url'),
    _columns.stream_id.is_not_distinct_from(bindparam('old_stream_id')),
    _columns.stream_name.is_not_distinct_from(bindparam('old_stream_name')),
    _columns.channel_id.is_not_distinct_from(bindparam('old_channel_id')),
    _columns.reason.is_not_distinct_from(bindparam('old_reason')),
    cast(_columns.marked_dead_at, String).is_not_distinct_from(bindparam('old_marked_at')),
)


def _remove_unchanged(session, rows):
    """Use one transaction and bounded executemany calls with six parameters per row."""
    removed = 0
    for start in range(0, len(rows), 500):
        result = session.connection().execute(_remove, rows[start:start + 500])
        if result.rowcount < 0:
            raise RuntimeError("The database did not confirm the dead stream removal count")
        removed += result.rowcount
    return removed


def cleanup_missing(session, current_urls, channel_id=None):
    """Collect absent URLs from the tracker, never bind the entire provider playlist."""
    statement = _snapshot
    if channel_id is not None:
        statement = statement.where(_columns.channel_id == channel_id)
    candidates = []
    for row in session.execute(statement).mappings():
        if row['old_url'] in current_urls or row['old_reason'] == 'low_quality':
            continue
        if channel_id is not None and row['old_reason'] == 'silent_audio':
            continue
        candidates.append(dict(row))
    return _remove_unchanged(session, candidates)


def reset_channel(session, channel_id):
    """An explicit reset before rechecking a channel includes all reasons."""
    if channel_id is None:
        return 0
    statement = _snapshot.where(_columns.channel_id == channel_id)
    return _remove_unchanged(session, [dict(row) for row in session.execute(statement).mappings()])


def reset_urls(session, urls):
    """An explicit reset by URL must work on older SQLite builds with 999 bind slots."""
    requested = list(dict.fromkeys(urls))
    candidates = []
    for start in range(0, len(requested), 900):
        statement = _snapshot.where(_columns.url.in_(requested[start:start + 900]))
        candidates.extend(dict(row) for row in session.execute(statement).mappings())
    return _remove_unchanged(session, candidates)
