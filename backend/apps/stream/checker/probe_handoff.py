"""Transfer already reserved probes to the next channel without a join at the first one."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import time


class CarriedProbes:
    """Share pending providers with the new scheduler under its transition lock."""

    def __init__(self):
        self.accounts = {}
        self.live = {}
        self.scheduler = None

    def attach(self, scheduler):
        self.scheduler = scheduler
        for sid, aid in self.accounts.items():
            scheduler.carry(aid, self.live[sid])

    def complete(self, sid):
        aid = self.accounts.pop(sid, None)
        if aid is not None and self.scheduler is not None:
            self.scheduler.primary_released(self.live.pop(sid))
            self.scheduler.primary_finished(aid)


class ProbeHandoff:
    """One bounded pool for spare workers, owned and drained by the channel pair.

    Both scheduler calls use the same semaphore and account reservations. The
    first scheduler's transition lock serializes the transfer of started and
    completed callbacks. The second scheduler takes only its own progress lock.
    Never join workers while holding either lock or the service lock.
    """

    def __init__(self, options, limit, candidates, cancel):
        self._lock = options['capacity_transition_lock']
        self._cancel = cancel
        self._slots = options.get('probe_slots') or threading.BoundedSemaphore(limit)
        self._limit = limit
        self._executor = ThreadPoolExecutor(max_workers=min(limit, candidates, 64),
                                            thread_name_prefix='next-channel')
        self._running = {}
        self._confirmed = {}
        self._settled = threading.Event()
        self._settled.set()
        self._publish = None
        self._defer = None
        self._meter = threading.Lock()
        self.authority = threading.RLock()
        self._active = self.peak = 0

    def options(self):
        return dict(spare_executor=self._executor, probe_slots=self._slots)

    def protect_refresh(self, kwargs):
        # A regular channel refresh temporarily revokes all old routes. Wait
        # for the complete publication, then perform the actual viewer and
        # permission check even if the refresh failed.
        check = kwargs.get('preempt_check')
        if check is None:
            return

        def preempt():
            if self._cancel.is_set():
                return True
            with self.authority:
                return check()

        kwargs['preempt_check'] = preempt

    @contextmanager
    def measuring(self, sid=None):
        live = None
        if sid is not None:
            with self._lock:
                live = self._running[sid][3]
                live.set()
        with self._meter:
            self._active += 1
            self.peak = max(self.peak, self._active)
        try:
            yield
        finally:
            if live is not None:
                live.clear()
            with self._meter:
                self._active -= 1

    def start(self, row, profile):
        with self._lock:
            self._settled.clear()
            self._running[row['id']] = (row, profile, time.time(), threading.Event())

    def wait_for_results(self, deadline):
        """Allow already admitted callbacks to finish without holding any locks."""
        if not self._settled.is_set():
            self._settled.wait(max(0.0, deadline - time.monotonic()))

    def release(self, sid):
        with self._lock:
            attempt = self._running.pop(sid, None)
            if not self._running:
                self._settled.set()
            if self._defer and attempt:
                self._defer(attempt[0], 'checking_capacity')

    def finish(self, result):
        sid = result['stream_id']
        with self._lock:
            self._running.pop(sid, None)
            self._confirmed[sid] = result
            if not self._running:
                self._settled.set()
            if self._publish:
                self._publish(result)

    def restore_progress(self, progress):
        """Reattach later channels when the head of the window advances."""
        with self._lock:
            for sid, (_, _, _, live) in self._running.items():
                progress.start(sid)
                progress.carry(live, following=True)
            for sid, result in self._confirmed.items():
                progress.finish(sid, result)

    def claimed(self):
        with self._lock:
            return set(self._running) | set(self._confirmed)

    def count(self):
        with self._lock:
            return len(self._confirmed)

    def completed_results(self):
        """Only confirmed scheduler callbacks can survive a priority interruption."""
        with self._lock:
            return list(self._confirmed.values())

    def drain(self, *, cancel=False):
        if cancel:
            self._cancel.set()
        self._executor.shutdown(wait=True)
        self._publish = None
        self._defer = None

    def invalidate(self):
        self.drain(cancel=True)
        self._confirmed.clear()

    def apply_limit(self, limit):
        limit = max(1, limit)
        if limit < self._limit:
            # Finish existing reservations before switching to a smaller pool.
            self.drain()
            self._limit = limit
            self._slots = threading.BoundedSemaphore(limit)

    def consume(self, batch, schedule, options):
        expected = set(batch.by_id)
        if self.claimed() - expected:
            # Newly protected sources cannot be restored by a late completion.
            self.drain(cancel=True)
            self._confirmed = {sid: value for sid, value in self._confirmed.items() if sid in expected}
        completed = 0
        carried = CarriedProbes()
        rolling = bool(options.get('spare_streams'))

        def publish(result):
            nonlocal completed
            if result['stream_id'] in expected:
                with options['capacity_transition_lock']:
                    carried.complete(result['stream_id'])
                    completed += 1
                    options['progress_callback'](completed, len(expected), result)
            elif rolling:
                # The outgoing handoff owns these, never the incoming batch.
                options['progress_callback'](0, 0, result)

        def release(row, reason):
            with options['capacity_transition_lock']:
                if rolling:
                    # Preserve the claim until regular admission resolves this
                    # source, even if a different retry on its account ends.
                    batch.schedule_recheck.reserve(row)
                carried.complete(row['id'])
                options['defer_callback'](row, reason)

        def measure(**kwargs):
            if kwargs['stream_id'] not in expected:
                return options['check_function'](**kwargs)
            with self.measuring():
                return options['check_function'](**kwargs)

        def regular(ids, *, retry=False):
            pending = [row for row in batch.streams if row['id'] in ids]
            if batch.service.abort_current_check.is_set():
                return []
            # All primary sources can already be live at handoff. Their real
            # measurements still create an opportunity for the next channel.
            if not pending and (retry or not rolling or not carried.accounts):
                return []
            return schedule(**{
                **options, 'streams': pending, 'probe_slots': self._slots,
                **({'carried_probes': carried} if rolling else {}),
                **({'spare_streams': None} if retry and rolling else {}),
                'check_function': measure, 'progress_callback': lambda _i, _n, result: publish(result),
            })

        try:
            with self._lock:
                claimed = self.claimed() & expected
                for result in self._confirmed.values():
                    publish(result)
                for sid, (row, profile, started, live) in self._running.items():
                    if sid in expected:
                        if rolling:
                            carried.accounts[sid] = row.get('m3u_account_id') or row.get('m3u_account')
                            carried.live[sid] = live
                        options['start_callback'](row, profile, started_at=started,
                                                  **({'carried_live': live} if rolling else {}))
                self._publish = publish
                self._defer = release
            # The normal pass can begin before an earlier probe has finished.
            ordinary = regular(expected - claimed)
        except BaseException:
            self.drain(cancel=True)
            raise
        self.drain()
        # A viewer can preempt an early probe even after the channel changes.
        # Only unconfirmed IDs go back through regular admission.
        early = [row for sid, row in self._confirmed.items() if sid in expected]
        retries = regular(claimed - self._confirmed.keys(), retry=True)
        batch.peak_probe_slots = self.peak
        return early + ordinary + retries
