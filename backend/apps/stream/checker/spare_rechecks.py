"""Keep lightweight retries and independent full probes on one reservation ledger."""

from .spare_capacity import account_id


class SpareRechecks:
    """Callbacks share the primary scheduler's capacity transition lock."""

    def __init__(self, pair, schedule, basis_params, stagger, measure, start, release, finish):
        self.pair = pair
        self.schedule = schedule
        self.params = basis_params
        self.stagger = stagger
        self.measure = measure
        self.start = start
        self.release = release
        self.finish = finish
        self.pending = {}
        self.started = set()
        self.lent_accounts = set()

    def reserve(self, row):
        """A provider can have several retries, including nonadjacent ones."""
        self.pending.setdefault(account_id(row), set()).add(row['id'])

    def resolve(self, row):
        aid = account_id(row)
        if aid in self.pending:
            self.pending[aid].discard(row['id'])
            if not self.pending[aid]:
                del self.pending[aid]

    def admitted(self, row):
        # A preempted measurement goes back to normal admission. It must not
        # be started speculatively again, even after it leaves the handoff.
        self.started.add(row['id'])
        self.lent_accounts.add(account_id(row))

    def __call__(self, **options):
        pair = self.pair
        common = {**options, **pair.handoff.options()}

        def check(**kwargs):
            if kwargs['stream_id'] in pair.plans:
                return self.measure(**kwargs)
            with pair.progress.probing(kwargs['stream_id']):
                return options['check_function'](**kwargs)

        with options['capacity_transition_lock']:
            # Each serial retry is a new admission opportunity. Keep the
            # two-channel mode's single wave per provider. A rolling window
            # can fill a released slot again, but never with the same stream.
            retry, = options['streams']
            aid = account_id(retry)
            excluded = set(self.pending) | {aid}
            if 'spare_signal' not in common:
                excluded.update(self.lent_accounts)
            candidates = [
                row for row in pair.spare
                if row['id'] not in self.started and account_id(row) not in excluded
            ] if not pair.cancel.is_set() else []
        common['check_function'] = check

        def start(row, profile):
            if row['id'] in pair.plans:
                self.start(row, profile)
            else:
                options['start_callback'](row, profile)

        def finish(done, total, result):
            if result['stream_id'] in pair.plans:
                self.finish(done, total, result)

        if candidates:
            common.update(
                start_callback=start, progress_callback=finish,
                spare_streams=candidates, spare_cancel=pair.cancel,
                spare_release_callback=self.release, spare_params=self.params,
                stagger_delay=self.stagger,
            )
            if 'spare_signal' in common:
                common['spare_excluded_accounts'] = excluded

        result = self.schedule(**common)
        with options['capacity_transition_lock']:
            self.resolve(retry)
        return result
