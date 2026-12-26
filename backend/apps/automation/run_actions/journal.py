"""Persist the plan and an intent before any external side effect."""
from datetime import datetime, timezone

from apps.database.connection import get_session
from apps.database.models import SystemSetting

from .plan import InvalidAction, require, fingerprint

KEY = 'automation-action-history:v1'


def read_history():
    with get_session() as db:
        item = db.get(SystemSetting, KEY)
        return item.value if item else []


def summary():
    return [{'run_id': run['run_id'], **step} for run in read_history() for step in run['steps']]


def _now():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    # The automation cycle guard serializes writers. UI requests can only read.
    def __init__(self, run_id, plan, catalog):
        self.items = read_history()
        self.run_id = run_id
        signature = fingerprint([plan, catalog])
        run = next((r for r in self.items if r['run_id'] == run_id), None)
        if run:
            require(run['signature'] == signature, 'The saved action plan or target configuration changed.')
        else:
            steps = [
                dict(phase=phase, id=step['id'], kind=step['kind'], profiles=step['profiles'],
                     state='planned', reason='', at=_now())
                for phase, entries in plan.items() for step in entries
            ]
            run = dict(run_id=run_id, signature=signature, steps=steps)
            self.items = [run, *self.items[:19]]
            self._save()
        self.rows = {(row['phase'], row['id']): row for row in run['steps']}

    def _save(self):
        try:
            with get_session() as db, db.begin():
                db.merge(SystemSetting(key=KEY, value=self.items))
        except Exception:
            raise InvalidAction('Could not save action state. Check storage before continuing.') from None

    def mark(self, phase, step, state, reason=''):
        self.rows[phase, step['id']].update(state=state, reason=reason, at=_now())
        self._save()
