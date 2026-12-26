"""Read the administrator-owned allowlist. Only aliases go to browsers."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from .plan import IDENTIFIER, InvalidAction, require, TARGETS


def _endpoint(entry):
    require(isinstance(entry, dict) and entry.keys() <= {'url', 'token'}, 'Invalid endpoint settings.')
    url = entry.get('url')
    require(isinstance(url, str) and len(url) <= 4096, 'Provide a URL in the actions file.')
    parts = urlsplit(url)
    require(parts.scheme in ('http', 'https') and parts.hostname and not parts.fragment
            and parts.username is None and parts.password is None, 'Invalid configured endpoint.')
    token = entry.get('token', '')
    require(isinstance(token, str) and all(32 < ord(c) < 127 for c in token), 'Invalid bearer token.')


def read_catalog():
    path = Path(os.environ.get('CONFIG_DIR', '/app/data')) / 'run-actions.json'
    if not path.exists():
        return {'mode': 'disabled'}
    try:
        require(path.is_file() and path.stat().st_size <= 256 * 1024, 'Invalid actions file.')
        data = json.loads(path.read_text(encoding='utf-8'))
        require(isinstance(data, dict) and data.keys() <= {
            'mode', 'helper', 'docker', 'connections', 'webhooks', 'external_restarts_disabled',
        }, 'Unexpected fields in run-actions.json.')
        require(data.setdefault('mode', 'simulation') in ('disabled', 'simulation', 'live'), 'Invalid action mode.')
        for name in ('webhooks', 'connections'):
            require(isinstance(data.get(name, {}), dict), 'Invalid endpoint list.')
            for alias, entry in data.get(name, {}).items():
                require(IDENTIFIER.fullmatch(alias), 'Invalid endpoint alias.')
                _endpoint(entry)
        aliases = data.get('docker', [])
        require(isinstance(aliases, list) and all(IDENTIFIER.fullmatch(alias) for alias in aliases)
                and len(set(aliases)) == len(aliases), 'Invalid Docker aliases.')
        if 'helper' in data:
            _endpoint(data['helper'])
            require(32 <= len(data['helper'].get('token', '')) <= 4096, 'Set a private Docker helper token.')
        return data
    except (OSError, ValueError, TypeError):
        raise InvalidAction('Review the administrator configuration in run-actions.json.') from None


def public_catalog(catalog):
    return {'mode': catalog['mode'], **{k: sorted(catalog.get(k, [])) for k in set(TARGETS.values())}}


def check_plan(plan, catalog):
    for steps in plan.values():
        for step in steps:
            require(catalog['mode'] != 'disabled', 'Run actions are disabled. Configure run-actions.json.')
            kind = step['kind']
            if kind in TARGETS:
                require(step['target'] in catalog.get(TARGETS[kind], []), 'A selected target is not configured.')
            if catalog['mode'] == 'live':
                if kind in ('restart', 'webhook'):
                    require(catalog.get('external_restarts_disabled') is True,
                            'Disable duplicate external restarts and explicitly confirm ownership.')
                if kind in ('restart', 'wait_healthy'):
                    require('helper' in catalog, 'Configure the Docker helper before using Docker steps.')
