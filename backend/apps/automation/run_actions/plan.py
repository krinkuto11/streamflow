"""Profile data contains references only. The operator owns all endpoints."""
from collections import defaultdict
from graphlib import TopologicalSorter, CycleError
import hashlib
import json
import re

PHASES = ('before', 'after')
KINDS = ('restart', 'wait_healthy', 'wait_idle', 'check_api', 'check_connection', 'delay', 'webhook')
TARGETS = {'restart': 'docker', 'wait_healthy': 'docker', 'check_connection': 'connections', 'webhook': 'webhooks'}
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')


class InvalidAction(ValueError):
    """Fixed user-facing errors, with no endpoint or response details."""


def require(condition, reason):
    if not condition:
        raise InvalidAction(reason)


def validate_actions(actions):
    require(isinstance(actions, dict) and actions.keys() <= set(PHASES), 'Use Before Run and After Run lists.')
    normalized = {}
    for phase in PHASES:
        steps = actions.get(phase, [])
        require(isinstance(steps, list) and len(steps) <= 32, 'Provide at most 32 actions per list.')
        ids = set()
        normalized[phase] = []
        for raw in steps:
            require(isinstance(raw, dict), 'Invalid action entry.')
            kind = raw.get('kind')
            require(kind in KINDS, 'Select an action type.')
            step = dict({'enabled': True, 'required': True, 'when': 'both', 'timeout': 30}, **raw)
            fields = {'id', 'kind', 'enabled', 'required', 'timeout', 'when'}
            if kind in TARGETS:
                fields.add('target')
            if kind == 'delay':
                fields.add('seconds')
            require(set(step) == fields, 'Supply only the fields for this action type.')
            for key in fields & {'id', 'target'}:
                require(isinstance(step[key], str) and IDENTIFIER.fullmatch(step[key]),
                        'Select an action ID and a configured alias.')
            require(step['id'] not in ids, 'An action ID can appear only once in each list.')
            ids.add(step['id'])
            require(step['when'] in ('manual', 'scheduled', 'both'), 'Select a Full Check trigger.')
            require(type(step['enabled']) is bool and type(step['required']) is bool, 'Invalid action switches.')
            require(type(step['timeout']) is int and 1 <= step['timeout'] <= 900,
                    'The timeout must be between 1 and 900 seconds.')
            if kind == 'delay':
                require(type(step['seconds']) is int and 1 <= step['seconds'] <= step['timeout'],
                        'Delay must fit in the step timeout.')
            normalized[phase].append(step)
    return normalized


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def combine(profiles, manual):
    """Topologically merge each list, retaining the contributing profile IDs."""
    lists = {str(pid): validate_actions(profile['run_actions']) for pid, profile in profiles.items()
             if profile and profile.get('run_actions')}
    result = {}
    for phase in PHASES:
        ordering = TopologicalSorter()
        definitions, restarts = {}, {}
        seen, members = {}, defaultdict(list)
        trigger = 'manual' if manual else 'scheduled'
        for pid in sorted(lists):
            previous = None
            for raw in lists[pid][phase]:
                if not raw['enabled'] or raw['when'] not in (trigger, 'both'):
                    continue
                step = {key: value for key, value in raw.items() if key not in ('enabled', 'when')}
                sid = step['id']
                if seen.setdefault(sid, step) != step:
                    raise InvalidAction('A shared action has conflicting definitions.')
                if step['kind'] == 'restart':
                    sid = restarts.setdefault(step['target'], sid)
                    step = dict(step, id=sid)
                if definitions.setdefault(sid, step) != step:
                    raise InvalidAction('Conflicting restart options for the same target.')
                if pid not in members[sid]:
                    members[sid].append(pid)
                ordering.add(sid, *([previous] if previous and previous != sid else []))
                previous = sid
        try:
            result[phase] = [dict(definitions[sid], profiles=members[sid]) for sid in ordering.static_order()]
        except CycleError:
            raise InvalidAction('Conflicting action order. Align the shared steps across profiles.') from None
        require(len(result[phase]) <= 128, 'The combined action sequence exceeds 128 steps.')
    return result
