"""Validate and stage incremental Dispatcharr changes before publishing any rows."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


class IncompleteDelta(Exception):
    """Only fixed reason codes should reach the status API."""


def parse_ids(values):
    """Dispatcharr IDs are unique positive integers (including decimal strings)."""
    if not isinstance(values, list):
        return None
    ids = set()
    for value in values:
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            try:
                value = int(value)
            except ValueError:
                return None
        if type(value) is not int or value <= 0 or value in ids:
            return None
        ids.add(value)
    return ids


def read_inventory(fetcher):
    inventory = fetcher.fetch_all_ids()
    if not isinstance(inventory, dict) or not all(
        isinstance(inventory.get(kind), set) for kind in ('channels', 'streams')
    ):
        raise IncompleteDelta('id_list_unavailable')
    return inventory


@dataclass(frozen=True)
class Changes:
    added: set
    removed: set
    ratio: float

    @classmethod
    def between(cls, cached, remote, protected=frozenset()):
        added = remote - cached
        removed = cached - remote - protected
        return cls(added, removed, (len(added) + len(removed)) / max(1, len(remote)))


@dataclass(frozen=True)
class FullRefreshGuard:
    """Keep the original inventory contract on a large-delta full fetch."""

    inventory: dict
    protected: set
    revision: int
    generation: int

    def matches(self, streams, channels, deleted_hidden=frozenset()):
        return (
            streams.valid_ids == self.inventory['streams']
            and all(type(key) is int for key in streams.valid_ids)
            and len(streams.rows) == len(streams.by_id)
            and channels.by_id.keys() == self.inventory['channels'] | (self.protected - deleted_hidden)
            and all(type(key) is int for key in channels.by_id)
            and len(channels.rows) == len(channels.by_id)
        )


def _read_rows(fetch, requested):
    """Read each missing ID at most twice. Never accept ambiguous results."""
    rows = {}
    pending = requested
    not_found = requested
    for _ in range(2):
        if not pending:
            break
        batch = fetch(sorted(pending))
        if not isinstance(batch, list):
            raise IncompleteDelta('invalid_batch')
        # Both detail attempts must independently confirm absence.
        not_found = not_found.intersection(getattr(batch, 'not_found', ()))
        for row in batch:
            key = row.get('id') if isinstance(row, dict) else None
            if type(key) is not int or key not in pending or key in rows:
                raise IncompleteDelta('invalid_batch')
            rows[key] = row
        pending = requested - rows.keys()
    return rows, pending, not_found


def verify_hidden_deletions(missing, inventory_ids, not_found):
    """Legacy lists can omit live hidden channels. Require a detail 404 as well."""
    if missing and (not isinstance(inventory_ids, set) or not missing.isdisjoint(inventory_ids)
                    or not missing.issubset(not_found)):
        raise IncompleteDelta('hidden_channels_unavailable')


@dataclass(frozen=True)
class Additions:
    streams: dict
    channels: dict
    vanished_streams: set
    deleted_hidden: set


def read_additions(fetcher, inventory, stream_ids, channel_ids, protected):
    """Resolve partial replies without treating an empty reply as deletion."""
    hidden = protected - inventory['channels']
    if not (stream_ids or channel_ids or hidden):
        return Additions({}, {}, set(), set())

    with ThreadPoolExecutor(max_workers=2) as pool:
        st = pool.submit(_read_rows, fetcher.fetch_streams_by_ids, stream_ids)
        ch = pool.submit(_read_rows, fetcher.fetch_channels_by_ids, channel_ids | hidden)
        streams, missing_streams, _ = st.result()
        channels, missing_channels, not_found = ch.result()

    deleted_hidden = missing_channels & protected
    verify_hidden_deletions(deleted_hidden, inventory['channels'], not_found)
    missing_channels -= deleted_hidden

    if missing_streams or missing_channels:
        # A concurrent deletion of a new ID is harmless only when the two
        # complete inventories differ by exactly the unresolved additions.
        latest = read_inventory(fetcher)
        for kind, missing in (('streams', missing_streams), ('channels', missing_channels)):
            if latest[kind] != inventory[kind] - missing:
                raise IncompleteDelta('incomplete_inventory')
    # A channel may already reference a new stream that disappeared mid-load.
    # Pass confirmed removals through even if they were never in the cache.
    return Additions(streams, channels, missing_streams, deleted_hidden)


def merge_channels(current, removed_channels, incoming, removed_streams):
    """Keep row order and never mutate lists held by readers of the old cache."""
    def clean(row):
        streams = row.get('streams')
        if removed_streams and isinstance(streams, list) and not removed_streams.isdisjoint(streams):
            return dict(row, streams=[sid for sid in streams if sid not in removed_streams])
        return row

    pending = incoming.copy()
    channels = [
        clean(pending.pop(old.get('id'), old)) for old in current
        if old.get('id') not in removed_channels
    ]
    channels.extend(clean(row) for row in pending.values())
    return channels
