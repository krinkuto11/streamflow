"""SQL tracker cleanup is scoped, version-checked and atomic across batches."""

from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from apps.database.manager import DatabaseManager
from apps.database.models import DeadStream
from apps.database.repositories import dead_stream_repository
from apps.stream.dead_streams_tracker import DeadStreamsTracker


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'tracker.db'}")

    @event.listens_for(engine, 'connect')
    def configure(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    DeadStream.__table__.create(engine)
    tracker = DeadStreamsTracker.__new__(DeadStreamsTracker)
    tracker.db = DatabaseManager(sessionmaker(bind=engine))
    try:
        yield engine, tracker
    finally:
        engine.dispose()


def _seed(engine, n, channel_id=493):
    with engine.begin() as connection:
        connection.execute(DeadStream.__table__.insert(), [
            dict(url=f"u{i}", stream_id=i, stream_name=f"Source {i}", reason="offline",
                 channel_id=channel_id, marked_dead_at=datetime(2026, 1, 1))
            for i in range(n)
        ])


def test_fresh_tracker_accepts_external_ids_without_local_channel_rows(store):
    engine, tracker = store
    assert tracker.mark_as_dead("u1", 1, "Source", channel_id=98765)
    assert tracker.get_dead_streams_count_for_channel(98765) == 1
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_list(dead_streams)").all() == []
        plan = connection.exec_driver_sql(
            "EXPLAIN QUERY PLAN SELECT * FROM dead_streams WHERE channel_id=?", (98765,)
        ).one()[-1]
        assert "ix_dead_streams_channel_id" in plan


def test_playlist_and_channel_exclusions_are_distinct(store):
    engine, tracker = store
    assert tracker.mark_as_dead("quality", 1, "Low", 10, "low_quality")
    assert tracker.mark_as_dead("quiet", 2, "Silent", 10, "silent_audio")
    assert tracker.mark_as_dead("other", 3, "Other", 11, "offline")
    assert tracker.mark_as_dead("missing", 4, "Missing", 10, "offline")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO dead_streams (url, marked_dead_at) VALUES ('old', '2022-01-01 10:11:12')"
        )
        connection.exec_driver_sql("INSERT INTO dead_streams (url) VALUES ('unknown')")
    assert tracker.cleanup_removed_streams(set(), channel_id=10) == 1
    assert set(tracker.get_dead_streams()) == {"quality", "quiet", "other", "old", "unknown"}
    assert tracker.cleanup_removed_streams({"other", "quiet"}) == 2
    assert set(tracker.get_dead_streams()) == {"quality", "quiet", "other"}
    assert tracker.cleanup_removed_streams({"other"}) == 1
    assert set(tracker.get_dead_streams()) == {"quality", "other"}


def test_intervening_writes_and_prior_removals_do_not_count_as_cleanup(store):
    engine, tracker = store
    _seed(engine, 9)
    with engine.connect() as reader:
        rows = [dict(row) for row in reader.execute(dead_stream_repository._snapshot).mappings()]

    with engine.begin() as writer:
        writer.exec_driver_sql("UPDATE dead_streams SET channel_id=494 WHERE url='u0'")
        writer.exec_driver_sql("UPDATE dead_streams SET reason='low_quality' WHERE url='u1'")
        writer.exec_driver_sql("UPDATE dead_streams SET reason='silent_audio' WHERE url='u2'")
        writer.exec_driver_sql("UPDATE dead_streams SET stream_id=999 WHERE url='u3'")
        writer.exec_driver_sql("UPDATE dead_streams SET stream_name=NULL WHERE url='u4'")
        writer.exec_driver_sql("UPDATE dead_streams SET marked_dead_at='2026-01-01 00:00:01' WHERE url='u5'")
        writer.exec_driver_sql("DELETE FROM dead_streams WHERE url='u6'")
        writer.exec_driver_sql("UPDATE dead_streams SET reason=NULL WHERE url='u7'")

    with tracker.db.session_scope() as session:
        assert dead_stream_repository._remove_unchanged(session, rows) == 1

    assert set(tracker.get_dead_streams()) == {"u0", "u1", "u2", "u3", "u4", "u5", "u7"}
    assert tracker.get_dead_reason("u1") == "low_quality"
    assert tracker.get_dead_reason("u2") == "silent_audio"


def test_cleanup_batches_more_than_sqlite_bind_limit_with_one_commit(store):
    engine, tracker = store
    _seed(engine, 1205)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER keep_one BEFORE DELETE ON dead_streams "
            "WHEN OLD.url='u1' BEGIN SELECT RAISE(IGNORE); END"
        )
    deletes, commits = [], []

    @event.listens_for(engine, 'before_cursor_execute')
    def count_calls(connection, cursor, statement, params, context, many):
        if statement.startswith("DELETE"):
            deletes.append((many, len(params)))

    @event.listens_for(engine, 'commit')
    def count_commits(connection):
        commits.append(1)

    present = {f"unused-{i}" for i in range(5000)} | {"u0"}
    assert tracker.cleanup_removed_streams(present, 493) == 1203
    assert deletes == [(True, 500), (True, 500), (True, 204)]
    assert len(commits) == 1
    assert set(tracker.get_dead_streams()) == {"u0", "u1"}


def test_late_batch_failure_rolls_back_prior_deletions_and_reports_zero(store):
    engine, tracker = store
    _seed(engine, 600)
    deletes = []

    @event.listens_for(engine, 'before_cursor_execute')
    def fail_late(connection, cursor, statement, params, context, many):
        if statement.startswith("DELETE"):
            deletes.append(1)
            if len(deletes) == 2:
                raise RuntimeError("https://test.invalid/private/path")

    with patch("apps.stream.dead_streams_tracker.logger") as logger:
        assert tracker.cleanup_removed_streams(set()) == 0
    assert len(deletes) == 2
    assert tracker.get_dead_streams_count_for_channel(493) == 600
    assert "private/path" not in str(logger.error.call_args)


def test_explicit_resets_keep_their_original_scopes(store):
    engine, tracker = store
    _seed(engine, 1205)
    assert tracker.mark_as_dead("quality", 2, "Low", 494, "low_quality")
    assert tracker.mark_as_dead("quiet", 3, "Silent", 494, "silent_audio")
    assert tracker.remove_dead_streams_for_channel(set()) == 0
    assert tracker.remove_dead_streams_for_channel({f"u{i}" for i in range(1200)}) == 1200
    assert tracker.remove_dead_streams_by_channel_id(494) == 2
    assert tracker.get_dead_streams_count_for_channel(493) == 5
    assert tracker.remove_dead_streams_by_channel_id(494) == 0
