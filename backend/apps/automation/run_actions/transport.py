"""Bounded requests to administrator-defined targets. Never log response bodies."""
import json
import time

import requests


def request(endpoint, timeout, *, body=None, helper=False):
    headers = {'Accept': 'application/json'}
    if endpoint.get('token'):
        headers['Authorization'] = 'Bearer ' + endpoint['token']
    # Ignore machine-wide netrc and proxy credentials. Never forward a bearer
    # token to a redirect or retry a POST with an ambiguous delivery status.
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.request('GET' if body is None else 'POST', endpoint['url'], headers=headers,
                                 json=body, allow_redirects=False, stream=True, timeout=timeout) as response:
                if not 200 <= response.status_code < 300:
                    return 'failed', f'HTTP {response.status_code}'
                if helper:
                    state = json.loads(response.raw.read(2049)).get('state')
                    if state not in ('pending', 'succeeded', 'failed', 'unknown', 'missing', 'starting', 'healthy', 'unhealthy'):
                        return 'unknown', 'Invalid or missing helper confirmation.'
                    return state, ''
                return 'succeeded', 'HTTP request accepted.'
    except (requests.RequestException, OSError, ValueError, AttributeError, TypeError):
        return 'unknown', 'Request timed out or delivery could not be verified.'


def helper_status(catalog, payload, operation, limit):
    endpoint = catalog['helper']
    body = dict(payload, operation=operation, expires_at=int(time.time() + min(30, limit)))
    return request(dict(endpoint, url=endpoint['url'].rstrip('/') + '/v1/action'),
                   min(5, limit), body=body, helper=True)


def idle_for_restart(checker):
    """The calling cycle owns the checker. Reject all other work and unknown playback."""
    from apps.api.system_health import _read_proxy
    from apps.config.dispatcharr_config import get_dispatcharr_config
    from apps.udi import get_udi_manager
    from apps.stream.stream_session_manager import get_session_manager
    from apps.stream.teamarr_preflight_service import get_teamarr_preflight_service

    try:
        if _read_proxy({'config': get_dispatcharr_config, 'udi': get_udi_manager}) != {}:
            return False
        status = checker.get_status()
        queue = status['queue']
        if (not status['automation_cycle_active'] or status['checking'] or status['single_channel_check_active']
                or status['queue_execution_active'] or status['sync_batch_execution_active']
                or queue['queue_size'] or queue['in_progress']):
            return False
        preflight = get_teamarr_preflight_service().get_status()
        if (preflight['active_checks'] or preflight['queued_checks_count'] or preflight['queue_active_checks_count']
                or preflight.get('scan_status', {}).get('active') or get_session_manager().get_active_sessions()):
            return False
        return True
    except Exception:
        return False


def check_api():
    from apps.config.dispatcharr_config import get_dispatcharr_config
    from apps.core.auth import _get_auth_headers, _validate_auth_headers
    from apps.core.dispatcharr_gate import gate

    try:
        config = get_dispatcharr_config()
        status = gate.status(config)
        if not config.is_configured() or status['paused'] or status['retry_after']:
            return False
        return bool(_validate_auth_headers(_get_auth_headers(), fresh=True))
    except Exception:
        return False
