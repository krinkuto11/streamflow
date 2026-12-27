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
        self.reserved = set()
        self.offered = set()
        self.open = True

    def __call__(self, **options):
        # Only the first serial retry can open additional work. Already issued
        # probes keep their reservation. Every retry shares the same semaphore.
        pair = self.pair
        common = {**options, **pair.handoff.options()}

        def check(**kwargs):
            if kwargs['stream_id'] in pair.plans:
                return self.measure(**kwargs)
            with pair.progress.probing(kwargs['stream_id']):
                return options['check_function'](**kwargs)

        with options['capacity_transition_lock']:
            candidates = [
                row for row in pair.spare
                if account_id(row) not in self.reserved | self.offered
            ] if self.open and not pair.cancel.is_set() else []
            self.open = False
        if not candidates:
            return self.schedule(**{**common, 'check_function': check})

        def start(row, profile):
            if row['id'] in pair.plans:
                self.start(row, profile)
            else:
                options['start_callback'](row, profile)

        def finish(done, total, result):
            if result['stream_id'] in pair.plans:
                self.finish(done, total, result)

        return self.schedule(**{
            **common, 'check_function': check, 'start_callback': start, 'progress_callback': finish,
            'spare_streams': candidates, 'spare_cancel': pair.cancel,
            'spare_release_callback': self.release, 'spare_params': self.params,
            'stagger_delay': self.stagger,
            **({'spare_excluded_accounts': self.reserved} if 'spare_signal' in common else {}),
        })
