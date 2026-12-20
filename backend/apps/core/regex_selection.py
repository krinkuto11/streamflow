"""Identity of a common rule in channel configuration.

Playlist order does not affect matching. Both null and an empty list mean all
playlists. Keep the original order and priority of surviving SQL rows intact.
"""


class StaleRegexSelection(Exception):
    """The channel changed after the caller prepared its edit."""

    def __init__(self, current):
        super().__init__("The channel configuration changed. Reload and retry.")
        self.current = current


def ordered_channel_rules(rules):
    """Append unranked rules after explicit priorities and mirror SQL order."""
    next_priority = max((item["priority"] for item in rules if "priority" in item), default=-1) + 1
    for item in rules:
        if "priority" not in item:
            item["priority"] = next_priority
            next_priority += 1
    return sorted(rules, key=lambda item: item["priority"])


def rule_key(pattern, accounts):
    return pattern, tuple(sorted({int(account) for account in accounts or ()}))


def common_rules(patterns, channel_ids, *, by_playlist=False):
    """Count each channel once even if it contains duplicate rules."""
    groups = {}
    channels = dict.fromkeys(map(str, channel_ids))
    for channel_id in channels:
        config = patterns.get(channel_id, {})
        rules = config.get("regex_patterns")
        if rules is None:
            rules = config.get("regex", [])
        for item in rules:
            if isinstance(item, dict):
                text, accounts = item.get("pattern"), item.get("m3u_accounts")
            else:
                text, accounts = item, config.get("m3u_accounts")
            if text:
                key = rule_key(text, accounts if by_playlist else None)
                groups.setdefault(key, {})[channel_id] = None

    rows = []
    for (text, accounts), ids in groups.items():
        row = {
            "pattern": text,
            "channel_ids": list(ids),
            "count": len(ids),
            "percentage": round(100 * len(ids) / len(channels), 1),
        }
        if by_playlist:
            row["m3u_accounts"] = list(accounts) or None
        rows.append(row)
    rows.sort(key=lambda row: row["count"], reverse=True)
    return {"patterns": rows, "total_channels": len(channels), "total_patterns": len(rows)}
