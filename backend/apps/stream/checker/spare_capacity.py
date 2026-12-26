"""Identify repeatable routes for spare first-pass work. Never allocate a slot here."""

from collections import Counter
import ipaddress
from urllib.parse import unquote, urlsplit

from apps.core.provider_profile_access import account_access_reason, checking_account


def account_id(row):
    aid = row.get('m3u_account_id') or row.get('m3u_account')
    if (type(aid) is not int or aid <= 0 or row.get('is_custom')
            or any(row.get(k) not in (None, aid) for k in ('m3u_account', 'm3u_account_id'))):
        raise ValueError('unknown_account')
    return aid


def _route_login(url):
    address = urlsplit(url)
    if address.scheme not in ('http', 'https') or not address.hostname:
        raise ValueError('unsupported_source')
    path = address.path.strip('/').split('/')
    name = address.username
    if len(path) == 4 and path[0] == 'live':
        if name and unquote(name) != unquote(path[1]):
            raise ValueError('ambiguous_login')
        name = path[1]
    if name and unquote(name).strip():
        return unquote(name).strip().casefold()
    # A local unauthenticated tuner has no provider credential to lend.
    if not address.query and ipaddress.ip_address(address.hostname).is_private:
        return None
    raise ValueError('unknown_login')


def _routes(account, row, limiter, sources):
    profiles = account['profiles']
    if (not isinstance(profiles, list) or account.get('is_active') is not True
            or account_access_reason(account)):
        raise ValueError('unavailable_account')
    if not profiles:
        return {None: _route_login(row['url'])}
    routes = {}
    for profile in profiles:
        pid = profile.get('id')
        if profile.get('is_active') is False:
            continue
        if (type(pid) is not int or pid <= 0 or pid in routes or profile.get('is_active') is not True
                or type(profile.get('max_streams')) is not int or profile['max_streams'] <= 0):
            raise ValueError('unverified_route')
        ok, resolved, _ = limiter._resolve_profile_stream_url(row, profile)
        if not ok:
            raise ValueError('unverified_rewrite')
        if sources.setdefault(resolved, row['id']) != row['id']:
            raise ValueError('shared_source')
        user = _route_login(resolved)
        if (profile.get('is_default') is True and resolved != row['url']) or (
                profile.get('is_default') is not True and (not user or user == _route_login(row['url']))):
            raise ValueError('ambiguous_rewrite')
        if user in routes.values():
            raise ValueError('duplicate_login')
        routes[pid] = user
    if not routes:
        raise ValueError('no_active_route')
    return routes


def spare_candidates(udi, limiter, primary, following):
    """Only reuse a shared account once its primary work has finished.

    This is an upper bound on candidates. The scheduler still reserves a
    specific profile and a global worker non-blockingly at the moment of use.
    """
    primary_accounts = {account_id(row) for row in primary}
    if len(primary_accounts) < 2:
        return []
    snapshots = {}
    owners = {}
    profile_owners = {}
    routes = {}
    sources = {row['url']: row['id'] for row in primary + following}
    budgets = Counter()
    for row in primary + following:
        aid = account_id(row)
        if aid not in snapshots:
            snapshots[aid] = checking_account(udi, aid)
        account = snapshots[aid]
        if account['id'] != aid:
            return []
        mapping = _routes(account, row, limiter, sources)
        if mapping != routes.setdefault(aid, mapping):
            return []
        for pid, user in mapping.items():
            if pid is not None and profile_owners.setdefault(pid, aid) != aid:
                return []
            if user and owners.setdefault(user, aid) != aid:
                return []

    for aid in primary_accounts:
        if None not in routes[aid] and None not in routes[aid].values():
            available = limiter.get_available_slots(aid)
            if type(available) is int and available > 0:
                budgets[aid] = available
    allowed = []
    for row in following:
        aid = account_id(row)
        if budgets[aid] > 0 and udi.check_stream_can_run(row)[0] is True:
            budgets[aid] -= 1
            allowed.append(row)
    return allowed
