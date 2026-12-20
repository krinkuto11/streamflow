# Stream Matching

## Overview

Stream matching assigns streams from M3U playlists to channels in Dispatcharr. Each channel can be matched using **regex patterns**, **TVG-ID**, or both. Matching runs as the second step of the automation pipeline.

---

## Regex Patterns

Each channel can have multiple regex patterns. Patterns are stored in `channel_regex_config.json`.

### Pattern format

```json
{
  "patterns": {
    "42": {
      "name": "CNN",
      "enabled": true,
      "match_by_tvg_id": false,
      "regex_patterns": [
        { "pattern": ".*CNN.*", "m3u_accounts": null },
        { "pattern": ".*CNN HD.*", "m3u_accounts": [1, 3] }
      ]
    }
  }
}
```

| Field             | Description                                                            |
| ----------------- | ---------------------------------------------------------------------- |
| `enabled`         | Whether this channel participates in regex matching                    |
| `match_by_tvg_id` | Enable TVG-ID matching for this channel                                |
| `regex_patterns`  | List of pattern objects                                                |
| `pattern`         | Python regex string                                                    |
| `m3u_accounts`    | List of M3U account IDs this pattern applies to. `null` = all accounts |

### Pattern rules

- Matching is case-sensitive by default (global setting in `channel_regex_config.json`)
- Literal spaces in patterns are converted to `\s+` automatically — flexible whitespace matching
- If `match_by_tvg_id` is enabled, **catch-all patterns** (`.*`, `^.*$`, `.+`, `^.+$`) are ignored to prevent unintended mass-matching

Monitoring sessions combine a channel's patterns into an OR filter. Leading
Python flags such as `(?i)` or `(?m)` apply only to their own alternative when
combined, so one pattern cannot change another pattern's flag settings. Stored
patterns and the regular provider-aware matching rules are not rewritten.

### `CHANNEL_NAME` variable

Use `CHANNEL_NAME` in a pattern to substitute the channel's actual name at match time:

```
.*CHANNEL_NAME.*
```

Useful for mass-assigning a template pattern to many channels.

---

## TVG-ID Matching

When `match_by_tvg_id: true` is set on a channel, StreamFlow also checks whether a stream's TVG-ID matches the channel's TVG-ID in Dispatcharr. TVG matching is evaluated before regex by default.

Priority order is configurable per-channel (TVG first or regex first).

## Match previews

The channel list and global preview use the channel's own configuration when
present, even if it is empty. Otherwise they inherit group matching rules.
Both use the active profile's match order and the global case sensitivity
setting. Disabling regex leaves TVG-ID matching available. When TVG-ID matching
is enabled, previews ignore the four catch-all expressions listed above.
The pattern editor still lets you test a single expression on its own.

Counts include each matching stream once per channel, including separate streams
with identical names. Live preview results follow stream order and stop at the
requested limit. If multiple regexes match, the preview displays the highest
priority and uses the last matching pattern to break ties.

Previews show rule matches before discovery applies assignment filters such as
dead stream handling and existing channel membership. Each discovery run prepares
its selected channel rules once. Edits take effect on the next run.

---

## Mass Regex Assignment

Assign a pattern to multiple channels at once from the UI (**Channel Configuration → Mass Regex**). Supports per-pattern M3U account filtering and the `CHANNEL_NAME` variable.

---

### Editing shared rules

In **Channel Configuration**, select channels and open **Mass Regex Edit**.
Each row shows the regex and the playlists it applies to. The same regex can
appear in several rows when the playlist selections differ. **Edit Selected**
and **Delete Selected** act on the checked rows within the selected channels.

Deletion commits once per channel. If any selected rule disappeared from a
channel, StreamFlow skips that channel and refreshes the list. Review the
updated, failed and skipped counts before retrying. Other rules retain their
playlist assignments and priorities. Removing the last rule preserves explicit
TVG-ID matching and disabled settings. A channel with default settings returns
to group inheritance. Find-and-replace previews show the old and new playlists
when the scope changes. If another edit is committed while the current edit is
being prepared, the affected channel is skipped. Review the refreshed rules
before retrying.

## Stream Validation

When `validate_existing_streams: true` is set on an Automation Profile, streams currently assigned to a channel are checked against the channel's patterns after each match step. Streams that no longer match any pattern are removed.

Enable `preserve_custom_streams` on the same profile to exempt custom streams (for example a fallback/slate stream added by a Dispatcharr plugin) from this removal. The same option also stops the stream checker from removing them as dead, cutting them with a stream limit, or ranking them above real streams; they stay last in the channel.

These settings are per-profile and only apply when the matching step is enabled for that profile.
