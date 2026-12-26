"""Restart reservations and restart-free receipt reconciliation."""

from contextlib import contextmanager
import json
import re
import sqlite3
import time

from engine import Denied, Missing, NAME

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
RUN_ID = re.compile(r"automation-[0-9]+-[0-9]+")
FIELDS = {"operation", "target", "run_id", "phase", "action_id", "expires_at"}
WORKERS = 4


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _object(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError()
    return obj


def targets(raw):
    mapping = _object(raw)
    for alias, name in mapping.items():
        if not IDENTIFIER.fullmatch(alias) or not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError()
    if len(set(mapping.values())) != len(mapping):
        raise ValueError()
    return mapping


def parse(raw, now):
    data = _object(raw)
    if (data.keys() != FIELDS or data["operation"] not in ("health", "receipt", "restart")
            or data["phase"] not in ("before", "after")
            or type(data["expires_at"]) is not int or not now < data["expires_at"] <= now + 915
            or any(not isinstance(data[key], str) or not IDENTIFIER.fullmatch(data[key])
                   for key in ("run_id", "action_id", "target"))
            or not RUN_ID.fullmatch(data["run_id"])):
        raise ValueError()
    return data


class Receipts:
    """One local persistent database per helper. No credentials or raw Docker replies."""

    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS receipts (
                    run_id TEXT NOT NULL, phase TEXT NOT NULL, action_id TEXT NOT NULL,
                    target TEXT NOT NULL, container TEXT NOT NULL, started REAL NOT NULL,
                    issued REAL, state TEXT NOT NULL,
                    PRIMARY KEY (run_id, phase, action_id),
                    UNIQUE (run_id, phase, target),
                    UNIQUE (run_id, phase, container)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS by_state ON receipts(state)")
            # A crash can land on either side of the Docker request. Never
            # resume a pending restart, even if its original deadline is valid.
            db.execute("""UPDATE receipts SET state = CASE WHEN issued IS NULL
                          THEN 'failed' ELSE 'unknown' END WHERE state = 'pending'""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA temp_store=MEMORY")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def find(self, data):
        with self.transaction() as db:
            row = db.execute("""SELECT * FROM receipts WHERE run_id=:run_id AND phase=:phase
                                AND (action_id=:action_id OR target=:target)""", data).fetchone()
        if row and (row["action_id"] != data["action_id"] or row["target"] != data["target"]):
            raise Denied
        return row

    def reserve(self, data, container):
        with self.transaction() as db:
            active = db.execute("SELECT container FROM receipts WHERE state='pending'").fetchall()
            if len(active) >= WORKERS or any(r["container"] == container.id for r in active):
                raise Denied
            db.execute("""INSERT INTO receipts (run_id, phase, action_id, target, container, started, state)
                          VALUES (:run_id, :phase, :action_id, :target, :container, :started, 'pending')""",
                       {**data, "container": container.id, "started": container.started})

    def mark_issued(self, data, now):
        with self.transaction() as db:
            count = db.execute("""UPDATE receipts SET issued=:issued
                                  WHERE run_id=:run_id AND phase=:phase AND action_id=:action_id
                                  AND state='pending' AND issued IS NULL""", {**data, "issued": now}).rowcount
            if count != 1:
                raise Denied

    def finish(self, data, state):
        with self.transaction() as db:
            db.execute("""UPDATE receipts SET state=:state
                          WHERE run_id=:run_id AND phase=:phase AND action_id=:action_id
                          AND state IN ('pending', 'unknown')""", {**data, "state": state})


class Controller:
    """The HTTP server submits requests serially. Only the Docker operation runs in a worker."""

    def __init__(self, engine, receipts, read_targets, submit, clock=time.time):
        self.engine = engine
        self.receipts = receipts
        self.read_targets = read_targets
        self.submit = submit
        self.clock = clock

    def handle(self, data):
        try:
            alias = data["target"]
            name = self.read_targets().get(alias)
            if not name:
                return "failed"
            if data["operation"] == "health":
                return self.engine.inspect(name, alias).health
            row = self.receipts.find(data)
            if row:
                if row["state"] == "unknown":
                    return self._reconcile(data, row, name)
                return row["state"]
            if data["operation"] == "receipt":
                return "missing"
            current = self.engine.inspect(name, alias)
            if not current.running or self.clock() >= data["expires_at"]:
                return "failed"
            self.receipts.reserve(data, current)
            try:
                self.submit(self._restart, data, name, current)
            except Exception:
                self.receipts.finish(data, "failed")
                return "failed"
            return "pending"
        except Missing:
            return "missing" if data["operation"] == "health" else "failed"
        except (Denied, sqlite3.IntegrityError):
            return "failed"
        except Exception:
            return "unknown"

    def _restart(self, data, name, original):
        state = "failed"
        try:
            if self.read_targets().get(data["target"]) != name:
                return
            current = self.engine.inspect(name, data["target"])
            if (not current.running or current.id != original.id or current.started != original.started
                    or self.clock() >= data["expires_at"]):
                return
            self.receipts.mark_issued(data, self.clock())
            # SQLite may have waited for a lock. Check the deadline again.
            if self.clock() >= data["expires_at"]:
                return
            state = "unknown"
            state = self.engine.restart(current.id)
        except Exception:
            # Before dispatch the operation failed. After dispatch its outcome
            # is ambiguous and can only be resolved by inspecting the same ID.
            pass
        finally:
            self.receipts.finish(data, state)

    def _reconcile(self, data, row, name):
        try:
            current = self.engine.inspect(name, data["target"])
        except Exception:
            return "unknown"
        # Verify the desired effect on the original ID, within the dispatch
        # window. An unrelated later start must not close an ambiguous receipt.
        if (row["issued"] is not None and current.id == row["container"] and current.running
                and current.started > row["started"] and row["issued"] <= current.started <= row["issued"] + 20):
            self.receipts.finish(data, "succeeded")
            return "succeeded"
        return "unknown"
