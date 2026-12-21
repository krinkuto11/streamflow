"""Read Dispatcharr's current JSON field before a whole-field stats PATCH."""

import json

from apps.core import http_transport
from apps.core.auth import _get_auth_headers, _refresh_token


def _channel_rows(base_url, channel_id, ids):
    query = ",".join(map(str, ids))
    url = f"{base_url}/api/channels/channels/{channel_id}/streams/stats/?ids={query}"

    def request():
        return http_transport.get(
            url, headers=_get_auth_headers(), timeout=10, allow_redirects=False,
        )

    response = request()
    if response.status_code == 401 and _refresh_token():
        response = request()
    if response.status_code in (404, 405):
        # Older installations may only expose the bulk stream lookup.
        return []
    if response.status_code != 200:
        raise ValueError(f"Unexpected statistics response ({response.status_code})")
    return response.json()


def _stats_by_id(rows, requested):
    """Distinguish an explicit null JSONField from missing or unreadable data."""
    if not isinstance(rows, list):
        raise ValueError("Invalid statistics response")
    result = {}
    for row in rows:
        sid = row.get("id") if isinstance(row, dict) else None
        if type(sid) is not int or sid not in requested or sid in result:
            raise ValueError("Unexpected or duplicate stream ID")
        # Never turn an unreadable value into {}. A PATCH would discard
        # Dispatcharr's own measurements and any fields added by other tools.
        stats = row["stream_stats"]
        if isinstance(stats, str):
            stats = json.loads(stats)
        if stats is not None and not isinstance(stats, dict):
            raise ValueError("Invalid stream statistics")
        result[sid] = {} if stats is None else stats
    return result


def read_stream_stats(fetcher, base_url, batch):
    """Fetch one bounded batch, including sources not assigned to a channel yet."""
    ids = list(dict.fromkeys(item["stream_id"] for item in batch))
    channels = {item.get("channel_id") for item in batch}
    channel_id = next(iter(channels)) if len(channels) == 1 else None
    stats = {}
    if type(channel_id) is int and channel_id > 0:
        rows = _channel_rows(base_url, channel_id, ids)
        stats = _stats_by_id(rows, ids)

    # One-off checks and mixed monitoring sessions need no channel scan.
    # The bulk endpoint is a metadata read. It never tunes a provider stream.
    missing = [sid for sid in ids if sid not in stats]
    if missing:
        rows = fetcher.fetch_streams_by_ids(missing)
        stats.update(_stats_by_id(rows, missing))
    return stats
