"""Share one scheduler admission round. Scoring and writes stay channel-local."""

import hashlib
import json
import logging
import threading
from collections import Counter
from urllib.parse import unquote, urlsplit

from apps.core.provider_profile_access import checking_account
from apps.stream.provider_checks import build_plans
from apps.stream.spare_probes import confirmed_spare
from apps.udi.channel_metadata import source_signature

from .overlap_progress import OverlapProgress
from .probe_handoff import ProbeHandoff
from .spare_rechecks import SpareRechecks
from .spare_capacity import account_id, spare_candidates


logger = logging.getLogger("apps.stream.stream_checker_service")


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).digest()


def _positive(value):
    return type(value) is int and value > 0


def _route_identity(udi, streams):
    """Keep admission policy and login rewrites separate from volatile viewer counts."""
    snapshot = []
    for aid in sorted({account_id(row) for row in streams}):
        account = checking_account(udi, aid)
        snapshot.append((
            [account.get(k) for k in ('id', 'username', 'is_active', 'max_streams', '_streamflow_profile_access')],
            [[p.get(k) for k in ('id', 'is_active', 'is_default', 'check_allowed', 'max_streams',
                                 'search_pattern', 'replace_pattern')] for p in account['profiles']],
        ))
    return _fingerprint(snapshot)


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


class _CancelSpare:
    def __init__(self, paused):
        self.paused = paused
        self.withdrawn = threading.Event()
        self.transferred = threading.Event()

    def is_set(self):
        return self.withdrawn.is_set() or (not self.transferred.is_set() and self.paused())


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
        self.spare = None
        self.progress = None
        self.handoff = None
        self.parked = False
        self.ahead = 0
        self.cancel = _CancelSpare(paused)

    def prepare(self, batch, udi, limiter, profile, force, recheck, limit, *, incoming=None, collect=False):
        """Speculation is optional. Reject uncertain inputs before reserving anything."""
        service = batch.service
        if not _positive(limit) or limit < 2 or self.stream_count < 1 or self.paused():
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
            rows = batch.streams + following
            ids = {s['id'] for s in rows}
            playing = udi.get_playing_stream_ids()
            if (first['id'] != self.first or second['id'] != self.second
                    or len(ids) != len(rows) or len({s['url'] for s in rows}) != len(rows)
                    or not isinstance(playing, (set, list))
                    or not all(_positive(sid) for sid in playing) or ids.intersection(playing)):
                return
            current_accounts = {account_id(row) for row in batch.streams}
            next_accounts = {account_id(row) for row in following}
            if collect:
                # The wider window verifies aliases and route ownership over
                # all channel rows together, before opening any executor.
                self.identities = {self.first: identity, self.second: following_identity}
                self.profile = _fingerprint(profile)
                self.plans = build_plans(following, checking, profile['id'], batch.analysis_params,
                                         batch.threshold_config, recheck)
                self.following = following
                self.name = second.get('name')
                self.limit = limit
                return True
            if incoming is not None:
                if incoming.handoff is None:
                    return
                if incoming.handoff.count() == len(batch.by_id):
                    return
            # A disjoint provider may also have multiple logins or a local
            # device. Use independent reservations instead of requiring a
            # single default route for the entire following channel.
            multi_route = any(
                len((udi.get_m3u_account_by_id(aid) or {}).get('profiles') or []) > 1
                for aid in current_accounts | next_accounts
            )
            if (incoming is not None or current_accounts & next_accounts or multi_route
                    or any(row['url'].lower().startswith(('rtsp:', 'rtsps:')) for row in rows)):
                # The next channel can borrow only idle slots, never an entire
                # second queue or its own set of worker limits.
                self.spare = spare_candidates(
                    udi, limiter, batch.streams, following, rolling=incoming is not None,
                )
                if not self.spare:
                    return
            else:
                if len(rows) > limit:
                    return
                routes = _routes(udi, limiter, batch.streams)
                following_routes = _routes(udi, limiter, following)
                if any(a & b for a, b in zip(routes, following_routes)):
                    return
            names = {aid: (udi.get_m3u_account_by_id(aid) or {}).get('name')
                     for aid in current_accounts | next_accounts}
            self.progress = OverlapProgress(
                self.generation, (self.first, first.get('name'), batch.streams),
                (self.second, second.get('name'), following), names,
            )
            self.identities = {self.first: identity, self.second: following_identity}
            self.routes = _route_identity(udi, self.spare) if self.spare is not None else None
            self.profile = _fingerprint(profile)
            self.plans = build_plans(following, checking, profile['id'], batch.analysis_params,
                                     batch.threshold_config, recheck)
            self.following = following
            self.limit = limit
            self.shared_slots = incoming.handoff.options()['probe_slots'] if incoming else None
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
            state['overlap_progress'] = self.progress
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
        streams = service._checker_fetch_channel_streams(cid)
        current = _identity(udi.get_channel_by_id(cid), streams)
        if (current != self.identities[cid] or _fingerprint(profile) != self.profile
                or service._checker_get_session_manager().is_channel_in_active_session(cid)):
            raise RuntimeError('channel_changed_during_measurement')
        # A provider policy change alone can be recovered by doing the ordinary
        # second pass with fresh reservations. Never replay the old credentials.
        if cid == self.second and not refresh and self.handoff is not None:
            if _route_identity(udi, self.spare) != self.routes:
                self.handoff.invalidate()
        if self.parked and _route_identity(udi, self.spare) != self.routes:
            raise RuntimeError('channel_changed_during_measurement')

    def park(self):
        """Detach from an already joined window. Never reopen its executors."""
        if self.handoff is None or not self.handoff.count():
            return False
        self.results = self.handoff.completed_results()
        self.peak = self.handoff.peak
        self.handoff = self.progress = None
        self.parked = True
        return True

    def can_resume(self, service, udi, channel, streams, profile, plans):
        """After intervening work, stale early probes fall back to a normal pass."""
        try:
            return (
                service._sync_batch_generation == self.generation
                and _identity(channel, streams) == self.identities[self.second]
                and _fingerprint(profile) == self.profile
                and _route_identity(udi, self.spare) == self.routes
                and all(plan.fingerprint == self.plans[sid].fingerprint for sid, plan in plans.items())
            )
        except Exception as exc:
            logger.debug("Discarding parked probes (%s)", type(exc).__name__)
            return False

    def close(self):
        if self.handoff is not None:
            self.handoff.drain(cancel=True)
            if self.progress and self.progress.primary == self.first:
                self.progress.close_round()

    def before_loop_checks(self, cid):
        if self.handoff is not None and cid == self.first:
            self.handoff.drain(cancel=True)

    def refresh_claims(self):
        """A viewer, a loop check or a pause may have withdrawn the final probe."""
        if self.handoff is not None:
            if self.paused():
                self.handoff.drain(cancel=True)
            self.ahead = len(self.handoff.claimed())

    def take_over(self):
        if self.handoff is None:
            return True
        self.refresh_claims()
        if not self.ahead and self.paused():
            return False
        # A pause during the ordinary second channel should let it finish.
        self.cancel.transferred.set()
        return True

    def evidence(self, channel_id):
        """Record actual overlap at A and the number of carried results at B."""
        if not self.started:
            return {}
        if channel_id == self.second:
            return {'overlap_streams': self.handoff.count() if self.handoff else len(self.results or [])}
        return {
            'overlap_admissions': 1,
            'overlap_pairs': int(self.progress.overlapped),
            'overlap_streams': 0,
        }

    def _consume(self, batch, schedule, options):
        # A newly protected stream may no longer be present in the work list.
        # Never reinstate it, count it twice or report a declined slot as dead.
        expected = {s['id'] for s in batch.streams}
        if (self.results is None or not expected.issubset(self.plans)
                or any(batch.plans[sid].fingerprint != self.plans[sid].fingerprint for sid in expected)):
            raise RuntimeError('channel_changed_during_measurement')
        if self.handoff is not None:
            return self.handoff.consume(batch, schedule, options)
        early = [r for r in self.results if r['stream_id'] in expected]
        batch.peak_probe_slots = self.peak
        for index, result in enumerate(early, 1):
            options['progress_callback'](index, len(expected), result)
        done = {r['stream_id'] for r in early}
        pending = [row for row in batch.streams if row['id'] not in done]
        if not pending or batch.service.abort_current_check.is_set():
            return early

        def finish(count, _total, result):
            options['progress_callback'](len(early) + count, len(expected), result)

        remaining = schedule(**{**options, 'streams': pending, 'progress_callback': finish})
        return early + remaining

    def _open_handoff(self, options):
        if self.shared_slots is not None:
            options['probe_slots'] = self.shared_slots
        self.handoff = ProbeHandoff(options, self.limit, len(self.spare), self.cancel.withdrawn)

    def _owner(self, sid):
        return self

    def dispatch(self, batch, schedule, **options):
        """Run one scheduler with one worker budget, then replay only measurement rows."""
        service = batch.service
        if batch.channel_id == self.second:
            return self._consume(batch, schedule, options)

        if self.spare is not None:
            self._open_handoff(options)

        active = completed = 0
        lock = threading.Lock()

        def measure(**kwargs):
            with self.progress.probing(kwargs['stream_id']):
                return run_probe(**kwargs)

        def run_probe(**kwargs):
            nonlocal active
            plan = self.plans.get(kwargs['stream_id'])
            if not plan:
                return options['check_function'](**kwargs)
            if self.handoff:
                handoff = self._owner(kwargs['stream_id']).handoff
                with handoff.measuring(kwargs['stream_id']):
                    handoff.protect_refresh(kwargs)
                    return plan.run(service._checker_analyze_stream, kwargs)
            with lock:
                active += 1
                self.peak = max(self.peak, active)
            try:
                return plan.run(service._checker_analyze_stream, kwargs)
            finally:
                with lock:
                    active -= 1

        # The scheduler serializes these callbacks under its transition lock.
        def start(row, profile, *, carried_live=None, **timing):
            if carried_live is not None:
                self.progress.carry(carried_live)
            self.progress.start(row['id'])
            if row['id'] not in self.plans:
                options['start_callback'](row, profile, **timing)
            elif self.handoff:
                retries.admitted(row)
                self._owner(row['id']).handoff.start(row, profile)

        def release(row):
            owner = self._owner(row['id'])
            owner.progress.release(row['id'])
            owner.handoff.release(row['id'])

        def defer(row, reason):
            self.progress.defer(row['id'], reason)
            if row['id'] not in self.plans:
                options['defer_callback'](row, reason)

        def finish(_done, _total, result):
            nonlocal completed
            owner = self._owner(result['stream_id'])
            owner.progress.finish(result['stream_id'], result)
            if result['stream_id'] not in self.plans:
                if self.handoff:
                    row = batch.by_id[result['stream_id']]
                    if service._needs_bitrate_recheck(result, options['retry_missing_bitrate']):
                        retries.reserve(row)
                    elif confirmed_spare(result):
                        retries.resolve(row)
                completed += 1
                options['progress_callback'](completed, len(batch.streams), result)
            elif self.handoff:
                owner.handoff.finish(result)

        if self.handoff:
            retries = batch.schedule_recheck = SpareRechecks(
                self, batch.recheck_scheduler, batch.basis_params, options['stagger_delay'], measure, start, release, finish,
            )
        extra = {'streams': batch.streams + self.following} if self.spare is None else {
            'spare_excluded_accounts': retries.pending.keys(),
            **self.handoff.options(),
            'spare_streams': self.spare, 'spare_cancel': self.cancel,
            'spare_release_callback': release,
        }
        try:
            combined = schedule(**{
                **options, **extra, 'check_function': measure,
                'start_callback': start, 'defer_callback': defer, 'progress_callback': finish,
            })
        except BaseException:
            self.close()
            raise
        if self.handoff:
            self.progress.primary_complete()
            if self.cancel.is_set() or service.abort_current_check.is_set():
                self.handoff.drain(cancel=True)
        else:
            self.progress.close_round()
        if service.abort_current_check.is_set():
            return []
        recorded = Counter(row['stream_id'] for row in combined)
        required = Counter(batch.by_id.keys())
        if self.spare is None:
            required.update(self.plans.keys())
        if recorded != required:
            raise RuntimeError('incomplete_channel_measurement')
        self.results = [row for row in combined if row['stream_id'] in self.plans]
        self.ahead = len(self.handoff.claimed()) if self.handoff else len(self.results)
        return [row for row in combined if row['stream_id'] in batch.by_id]
