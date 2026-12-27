"""Identify repeatable routes for spare first-pass work. Never allocate a slot here."""

from collections import Counter, defaultdict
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
    if address.scheme in ('rtsp', 'rtsps'):
        # A local device can have many independent tuning URLs. A query
        # identifies the programme, never a new pool of connections.
        host = ipaddress.ip_address(address.hostname)
        if (not host.is_private or host.is_loopback or host.is_link_local
                or host.is_unspecified or host.is_multicast or address.username is not None
                or address.fragment or address.port == 0):
            raise ValueError('unknown_device')
        return ('device', host)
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


def _routes(account, row, limiter, owners, source_ids):
    aid = account['id']
    raw = _route_login(row['url'])
    if raw:
        owners['login', raw].add(aid)
    profiles = account['profiles']
    if (not isinstance(profiles, list) or account.get('is_active') is not True
            or account_access_reason(account)):
        raise ValueError('unavailable_account')
    if not profiles:
        return {None: raw}
    routes = {}
    for profile in profiles:
        pid = profile.get('id')
        if profile.get('is_active') is False:
            continue
        if (type(pid) is not int or pid <= 0 or pid in routes or profile.get('is_active') is not True
                or type(profile.get('max_streams')) is not int or profile['max_streams'] <= 0):
            raise ValueError('unverified_route')
        owners['profile', pid].add(aid)
        ok, resolved, _ = limiter._resolve_profile_stream_url(row, profile)
        if not ok:
            raise ValueError('unverified_rewrite')
        user = _route_login(resolved)
        if user:
            owners['login', user].add(aid)
        owners['source', resolved].add(aid)
        if isinstance(user, tuple) and profile.get('is_default') is not True:
            raise ValueError('ambiguous_device')
        if (profile.get('is_default') is True and resolved != row['url']) or (
                profile.get('is_default') is not True and (not user or user == raw)):
            raise ValueError('ambiguous_rewrite')
        if user in routes.values():
            raise ValueError('duplicate_login')
        routes[pid] = user
        if source_ids.setdefault(resolved, row['id']) != row['id']:
            raise ValueError('collapsed_rewrite')
    if not routes:
        raise ValueError('no_active_route')
    return routes


def _device_conflicts(udi, devices):
    """Only lend an unambiguous RTSP device, even across nonadjacent providers."""
    if not devices:
        return set()
    uncertain = set(devices.values())
    try:
        streams = udi.get_streams(log_result=False)
        if not isinstance(streams, list):
            return uncertain
        seen = defaultdict(set)
        for row in streams:
            url = row.get('url')
            if not isinstance(url, str) or not url[:8].lower().startswith(('rtsp:', 'rtsps:')):
                continue
            try:
                host = ipaddress.ip_address(urlsplit(url).hostname)
            except ValueError:
                continue
            if host in devices:
                try:
                    seen[host].add(account_id(row))
                except ValueError:
                    seen[host].add(None)
        return {aid for host, aid in devices.items() if seen[host] != {aid}}
    except Exception:
        return uncertain


def spare_candidates(udi, limiter, primary, following, *, rolling=False, continuous=False):
    """Offer verified accounts once their primary work has finished.

    This is an upper bound on candidates. The scheduler still reserves a
    specific profile and a global worker non-blockingly at the moment of use.
    """
    following_accounts = {account_id(row) for row in following}
    snapshots = {}
    owners = defaultdict(set)
    source_ids = {}
    blocked = set()
    routes = {}
    devices = {}
    budgets = Counter()
    for row in primary + following:
        aid = account_id(row)
        try:
            if aid not in snapshots:
                snapshots[aid] = checking_account(udi, aid)
            account = snapshots[aid]
            if account['id'] != aid:
                blocked.add(aid)
                continue
            mapping = _routes(account, row, limiter, owners, source_ids)
            if mapping != routes.setdefault(aid, mapping):
                blocked.add(aid)
            for user in mapping.values():
                if isinstance(user, tuple):
                    devices[user[1]] = aid
        except Exception:
            # Keep unrelated, independently verified routes eligible.
            blocked.add(aid)
    for accounts in owners.values():
        if len(accounts) > 1:
            blocked.update(accounts)
    blocked.update(_device_conflicts(udi, devices))

    for aid in following_accounts - blocked:
        if None not in routes[aid] and None not in routes[aid].values():
            try:
                # During a handoff all slots may be held by the very probes
                # we are about to finish. Recheck actual capacity on admission.
                available = limiter.get_account_limit(aid) if rolling else limiter.get_available_slots(aid)
            except Exception:
                continue
            if type(available) is int and available > 0:
                budgets[aid] = available
    allowed = []
    for row in following:
        aid = account_id(row)
        if budgets[aid] <= 0:
            continue
        try:
            eligible = udi.check_stream_can_run(row)[0] is True
        except Exception:
            continue
        if eligible:
            if not continuous:
                budgets[aid] -= 1
            allowed.append(row)
    return allowed
