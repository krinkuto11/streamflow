"""Share one scheduler admission round. Scoring and writes stay channel-local."""

import hashlib
import json
import logging
import threading
from collections import Counter
from urllib.parse import unquote, urlsplit

from apps.stream.provider_checks import build_plans
from apps.udi.channel_metadata import source_signature

from .batch_forecast import wait_reasons


logger = logging.getLogger("apps.stream.stream_checker_service")


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).digest()


def _positive(value):
    return type(value) is int and value > 0


def _identity(channel, streams):
    ids = channel.get('streams')
    if (not isinstance(channel.get('uuid'), str) or not channel['uuid'] or not isinstance(ids, list)
            or not all(_positive(sid) for sid in ids) or not all(_positive(row['id']) for row in streams)
            or ids != [row['id'] for row in streams] or len(set(ids)) != len(ids)):
        raise ValueError('incomplete_assignment')
    return _fingerprint([channel['id'], channel['uuid'], channel.get('channel_group_id'),
                         ids, [source_signature(row) for row in streams]])


def _login(account, source):
    """Require a recognizable, unmodified login. Hosts alone are not credentials."""
    url = urlsplit(source['url'])
    if url.scheme not in ('http', 'https') or not url.hostname:
        raise ValueError('unsupported_source')
    names = {name.strip().casefold() for name in (
        account.get('username'), unquote(url.username or ''),
    ) if name}
    path = url.path.strip('/').split('/')
    if len(path) == 4 and path[0] == 'live':
        names.add(unquote(path[1]).strip().casefold())
    if len(names) != 1 or '' in names:
        raise ValueError('unknown_login')
    return names.pop()


def _routes(udi, limiter, streams):
    """Require finite, free slots and exactly one unambiguous default route."""
    accounts, logins, profile_ids = Counter(), set(), set()
    for row in streams:
        account_id = row.get('m3u_account_id') or row.get('m3u_account')
        if (not _positive(account_id) or row.get('is_custom')
                or any(row.get(k) not in (None, account_id) for k in ('m3u_account', 'm3u_account_id'))):
            raise ValueError('unknown_account')
        account = udi.get_m3u_account_by_id(account_id)
        if account['id'] != account_id or account.get('is_active') is not True:
            raise ValueError('inactive_account')
        profiles = account['profiles']
        if not isinstance(profiles, list) or len(profiles) > 1:
            raise ValueError('ambiguous_profile')
        if profiles:
            profile = profiles[0]
            # Dispatcharr creates this identity transformation on every new
            # account. Never infer that an arbitrary rewrite preserves a login.
            rewrite = (profile.get('search_pattern') or '', profile.get('replace_pattern') or '')
            if (not _positive(profile.get('id')) or profile.get('is_active') is not True
                    or profile.get('is_default') is not True
                    or rewrite not in (('', ''), ('^(.*)$', '$1'))
                    or udi.apply_profile_url_transformation(row, profile) != row['url']):
                raise ValueError('ambiguous_route')
            profile_ids.add(profile['id'])
        can_run, _ = udi.check_stream_can_run(row)
        if can_run is not True:
            raise ValueError('provider_unavailable')
        accounts[account_id] += 1
        logins.add(_login(account, row))
    for account_id, count in accounts.items():
        slots = limiter.get_available_slots(account_id)
        if not _positive(slots) or slots < count:
            raise ValueError('no_free_slot')
    return set(accounts), logins, profile_ids


class ChannelPair:
    """Only the immediately following channel can join an automation measurement."""

    def __init__(self, first, second, stream_count, generation, paused):
        self.first = first
        self.second = second
        self.stream_count = stream_count
        self.generation = generation
        self.paused = paused
        self.started = False
        self.shared_seconds = 0.0
        self.results = None
        self.peak = 0

    def prepare(self, batch, udi, limiter, profile, force, recheck, limit):
        """Speculation is optional. Reject uncertain inputs before reserving anything."""
        service = batch.service
        if (not _positive(limit) or self.stream_count < 1
                or self.stream_count + len(batch.streams) > limit or self.paused()):
            return
        try:
            checking = profile['stream_checking']
            if (checking.get('enabled') is not True or (not force and checking.get('grace_period'))
                    or service._checker_get_session_manager().is_channel_in_active_session(self.second)
                    or udi.is_channel_active(self.first) is not False
                    or udi.is_channel_active(self.second) is not False):
                return
            first = udi.get_channel_by_id(self.first)
            identity = _identity(first, batch.streams)
            routes = _routes(udi, limiter, batch.streams)
            # Do not let an early read swallow the normal grace invalidation.
            refresh = udi.refresh_channel_metadata(self.second)
            if refresh.get('success') is not True:
                return
            if refresh.get('changed_stream_ids') or refresh.get('channel_changed'):
                service.update_tracker.invalidate_checked_streams(self.second, refresh.get('changed_stream_ids', []))
                return
            second = udi.get_channel_by_id(self.second)
            following = service._checker_fetch_channel_streams(self.second)
            if len(following) != self.stream_count:
                return
            following_identity = _identity(second, following)
            following_routes = _routes(udi, limiter, following)
            if any(a & b for a, b in zip(routes, following_routes)):
                return
            rows = batch.streams + following
            ids = {s['id'] for s in rows}
            playing = udi.get_playing_stream_ids()
            if (first['id'] != self.first or second['id'] != self.second
                    or len(ids) != len(rows) or len({s['url'] for s in rows}) != len(rows)
                    or not isinstance(playing, (set, list))
                    or not all(_positive(sid) for sid in playing) or ids.intersection(playing)):
                return
            self.identities = {self.first: identity, self.second: following_identity}
            self.profile = _fingerprint(profile)
            self.plans = build_plans(following, checking, profile['id'], batch.analysis_params,
                                     batch.threshold_config, recheck)
            self.following = following
        except Exception as exc:
            logger.debug("Skipping optional channel overlap (%s)", type(exc).__name__)
            return
        if self.paused():
            return
        with service.lock:
            state = service.sync_batch_state
            if (service.abort_current_check.is_set() or not state.get('active')
                    or state.get('generation') != self.generation):
                return
            self.started = True
            state['in_progress'] = 2
            state['in_progress_streams_count'] += self.stream_count
            state['queued_streams_count'] -= self.stream_count

    def validate(self, service, udi, cid, profile, *, refresh=False):
        """Never apply an early result to a changed channel, profile or source."""
        if refresh:
            metadata = udi.refresh_channel_metadata(cid)
            if metadata.get('success') is not True:
                raise RuntimeError('channel_metadata_unavailable')
            service.update_tracker.invalidate_checked_streams(cid, metadata.get('changed_stream_ids', []))
        current = _identity(udi.get_channel_by_id(cid), service._checker_fetch_channel_streams(cid))
        if (current != self.identities[cid] or _fingerprint(profile) != self.profile
                or service._checker_get_session_manager().is_channel_in_active_session(cid)):
            raise RuntimeError('channel_changed_during_measurement')

    def dispatch(self, batch, schedule, **options):
        """Run one scheduler with one worker budget, then replay only measurement rows."""
        service = batch.service
        if batch.channel_id == self.second:
            expected = {s['id'] for s in batch.streams}
            if (self.results is None or expected != set(self.plans)
                    or any(batch.plans[sid].fingerprint != self.plans[sid].fingerprint for sid in expected)):
                raise RuntimeError('channel_changed_during_measurement')
            batch.peak_probe_slots = self.peak
            for index, result in enumerate(self.results, 1):
                options['progress_callback'](index, len(self.results), result)
            return self.results

        active = completed = 0
        lock = threading.Lock()
        waiting = {}

        def measure(**kwargs):
            nonlocal active
            plan = self.plans.get(kwargs['stream_id'])
            if not plan:
                return options['check_function'](**kwargs)
            with lock:
                active += 1
                self.peak = max(self.peak, active)
            try:
                return plan.run(service._checker_analyze_stream, kwargs)
            finally:
                with lock:
                    active -= 1

        # The scheduler serializes these callbacks under its transition lock.
        def publish(sid, reason=None):
            if reason:
                waiting[sid] = {'status': 'waiting_provider_limit', 'reason_detail': reason}
            elif waiting.pop(sid, None) is None:
                return
            with service.lock:
                state = service.sync_batch_state
                if state.get('active') and state.get('generation') == self.generation:
                    state['additional_wait_reasons'] = sorted(wait_reasons({'streams_detail': waiting.values()}))

        def start(row, profile):
            if row['id'] in self.plans:
                publish(row['id'])
            else:
                options['start_callback'](row, profile)

        def defer(row, reason):
            if row['id'] in self.plans:
                publish(row['id'], reason)
            else:
                options['defer_callback'](row, reason)

        def finish(_done, _total, result):
            nonlocal completed
            if result['stream_id'] in self.plans:
                publish(result['stream_id'])
            else:
                completed += 1
                options['progress_callback'](completed, len(batch.streams), result)

        combined = schedule(**{
            **options, 'streams': batch.streams + self.following, 'check_function': measure,
            'start_callback': start, 'defer_callback': defer, 'progress_callback': finish,
        })
        if service.abort_current_check.is_set():
            return []
        if Counter(row['stream_id'] for row in combined) != Counter([*batch.by_id, *self.plans]):
            raise RuntimeError('incomplete_channel_measurement')
        self.results = [row for row in combined if row['stream_id'] in self.plans]
        return [row for row in combined if row['stream_id'] in batch.by_id]
