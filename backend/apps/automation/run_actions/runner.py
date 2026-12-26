"""Execute the agreed action plan once. Publication and cleanup have separate outcomes."""
import time

from . import transport
from .catalog import read_catalog, check_plan
from .journal import Journal
from .plan import InvalidAction, combine, require

_EFFECTS = {'restart', 'webhook'}


def participating(profiles, *winners):
    ids = {pid for group in winners for pid in group if pid is not None}
    return {pid: profiles[pid] for pid in ids if profiles.get(pid)}


class Actions:
    def __init__(self, owner, checker, profiles, manual):
        self.owner = owner
        self.checker = checker
        self.plan = combine(profiles, manual)
        self.active = any(self.plan.values())
        if self.active:
            self.catalog = read_catalog()
            check_plan(self.plan, self.catalog)
            self.run_id = owner._current_run_id()
            self.log = Journal(self.run_id, self.plan, self.catalog)

    def _stopped(self):
        return self.owner._is_manual_stop_requested()

    def _wait(self, seconds):
        return self.owner._manual_stop_requested.wait(timeout=seconds)

    def _until(self, deadline, probe):
        while not self._stopped():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if probe(remaining) and time.monotonic() <= deadline:
                return True
            if self._wait(max(0, min(2, deadline - time.monotonic()))):
                break
        return False

    def _receipt(self, payload, deadline):
        while not self._stopped() and time.monotonic() < deadline:
            limit = deadline - time.monotonic()
            state, _ = transport.helper_status(self.catalog, payload, 'receipt', max(.1, limit))
            if state == 'succeeded':
                return 'succeeded', 'Restart confirmed by the helper.'
            if state == 'failed':
                return 'failed', 'The helper could not restart the target.'
            if self._wait(min(1, max(0, deadline - time.monotonic()))):
                break
        return 'unknown', 'No confirmed restart receipt. Verify the target before starting another run.'

    def _execute(self, phase, step, prior):
        kind = step['kind']
        limit = step['timeout']
        deadline = time.monotonic() + limit
        payload = dict(run_id=self.run_id, phase=phase, action_id=step['id'])
        target = step.get('target')
        if self.catalog['mode'] == 'simulation':
            return 'simulated', 'No request sent.'
        if kind in ('restart', 'wait_healthy'):
            payload['target'] = target
        if prior in ('pending', 'unknown') and kind in _EFFECTS:
            if kind == 'restart':
                return self._receipt(payload, deadline)
            return 'unknown', 'Webhook delivery is uncertain. No retry was sent.'
        if kind in _EFFECTS or kind == 'wait_idle':
            if not self._until(deadline, lambda _: transport.idle_for_restart(self.checker)):
                state = 'deferred' if phase == 'before' and step['required'] else 'skipped'
                return state, 'Playback, other work or an unknown viewer status prevented execution.'
            if kind == 'wait_idle':
                return 'succeeded', 'Playback and other checks are idle.'
        if kind in _EFFECTS:
            self.log.mark(phase, step, 'pending', 'Awaiting confirmation.')
            # Saving intent can block on storage. Never reuse the pre-write
            # authorization or playback sample to dispatch the operation.
            if not transport.idle_for_restart(self.checker) or self.catalog != read_catalog():
                state = 'deferred' if phase == 'before' and step['required'] else 'skipped'
                return state, 'Playback, work or action configuration changed before dispatch.'
            left = deadline - time.monotonic()
            if left < .1 or self._stopped():
                return 'skipped', 'Stopped or expired before dispatch.'
            if kind == 'webhook':
                return transport.request(self.catalog['webhooks'][target], left, body=payload)
            state, reason = transport.helper_status(self.catalog, payload, 'restart', left)
            if state in ('succeeded', 'failed'):
                return state, reason
            return self._receipt(payload, deadline)

        if kind == 'delay':
            ok = not self._wait(step['seconds'])
        elif kind == 'check_api':
            ok = self._until(deadline, lambda _: transport.check_api())
        elif kind == 'check_connection':
            def available(remaining):
                state, _ = transport.request(self.catalog['connections'][target], min(remaining, 5))
                return state == 'succeeded'
            ok = self._until(deadline, available)
        elif kind == 'wait_healthy':
            def healthy(remaining):
                return transport.helper_status(self.catalog, payload, 'health', remaining)[0] == 'healthy'
            ok = self._until(deadline, healthy)
        else:
            raise InvalidAction('Unrecognized Full Check action.')
        return ('succeeded', '') if ok else ('failed', 'Stopped or timed out waiting for readiness.')

    def run(self, phase):
        if not self.active or not self.plan[phase]:
            return 'none'
        # An admin may withdraw authorization or replace an endpoint during a run.
        require(self.catalog == read_catalog(), 'The action configuration changed. Review it before continuing.')
        outcome = 'succeeded'
        for step in self.plan[phase]:
            if self._stopped():
                raise InvalidAction('Action sequence stopped.')
            require(self.catalog == read_catalog(), 'The action configuration changed. Review it before continuing.')
            row = self.log.rows[phase, step['id']]
            prior = row['state']
            if prior == 'simulated' or (prior == 'succeeded' and step['kind'] in _EFFECTS | {'delay'}):
                continue
            self.owner._update_run_status(stage=phase + '_actions', stage_label=phase.title() + ' Run',
                                          message=f"Running {step['kind']} ({step['id']})")
            if step['kind'] in _EFFECTS and prior in ('failed', 'skipped'):
                state, reason = prior, row['reason']
            else:
                state, reason = self._execute(phase, step, prior)
                self.log.mark(phase, step, state, reason)
            if state not in ('succeeded', 'simulated'):
                outcome = 'warning'
                if step['required']:
                    raise InvalidAction(f"Required step {step['id']} was not confirmed. {reason}")
        return outcome
