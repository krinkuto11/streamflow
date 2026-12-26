# Transferring channel regex rules

## Review a file

1. Open **Channels → Channel tools → Export Regex**. Keep the download private.
   It contains channel and provider names, IDs, expressions and global matching
   settings. StreamFlow exports saved channel rules across the entire list,
   regardless of search, group, page or selection. Group rules, schedules,
   profiles, stream assignments and credentials are outside this export.
2. Open **Import Regex** and select a UTF-8 JSON file up to 8 MiB. The preview
   reads the full Dispatcharr channel list including hidden channels and the
   M3U account list including inactive accounts. Neither preview nor apply
   changes Dispatcharr. Cancel before applying to leave StreamFlow unchanged.
3. Choose a mode. **Merge** is the default. It replaces each listed channel's
   entire configuration, including its enabled and TVG-ID flags. A rule missing
   from a listed channel can disappear. Other channels and global matching
   settings stay as they are. **Replace all** additionally removes configurations
   for omitted channels and applies the file's global settings if present.
   A missing channel configuration can expose an inherited group rule.
   Check the separate confirmation even when zero channels will be deleted.
4. Review the counts and expand individual channels. Rules show the expression,
   priority and M3U account binding. A null or empty account list means all
   accounts. Lower priority numbers come first. The order of equal priorities
   is preserved. Search, filters and pagination only change the preview display.
5. Check every identity warning in Dispatcharr. A matching name never moves
   rules to a different ID. Unknown IDs block the import. Correct the source
   file and select it again. For a known ID with a changed name or identity,
   confirm that the current Dispatcharr object is the intended target. StreamFlow
   uses its current channel name. Older files without provider names require a
   separate confirmation for each referenced account. Cancel if unsure.
6. Select **Apply merge** or **Replace all**. StreamFlow reads both live lists
   again and compares the saved rules and global settings before writing.
   A stale preview triggers another review with cleared confirmations. If the
   connection is interrupted during a save, refresh the preview to see whether
   the complete change committed before submitting again.

Dispatcharr owns the IDs. The export includes channel UUIDs where available,
provider names and comparison values based on the configured Dispatcharr
address, account ID and available account creation timestamp. Moving Dispatcharr
can require confirmation even when the data stayed the same. Without a UUID or
creation timestamp, reuse of an ID with the same name at the same address may go
undetected. Inspect older files carefully after a reinstall. The comparison
values do not establish authorship. Only import files from a trusted source.

## API clients

Use `GET /api/regex-patterns/export?inventory=1` for files with identity
metadata. The unqualified GET retains its original response shape and works
without a live inventory. A small input file looks like this.

```json
{
  "patterns": {
    "17": {
      "name": "Sample",
      "enabled": true,
      "match_by_tvg_id": false,
      "regex_patterns": [
        {"pattern": "^CHANNEL_NAME$", "m3u_accounts": [8], "priority": 0}
      ]
    }
  },
  "identity": {
    "provider_names": {"8": "Sample provider"}
  },
  "global_settings": {"case_sensitive": true, "require_exact_match": false}
}
```

- Send `POST /api/regex-patterns/import/preview` with JSON fields `mode`
  (`merge` or `replace`) and `document` (the original file as a string). Passing
  text allows duplicate keys to be rejected before they overwrite each other.
- Review `channels`, `counts`, `rule_counts`, `global_settings`, `providers`
  and `conflicts`. The diff pairs exact rules first, then the same expression,
  then the same priority. Remaining rules appear as additions or deletions.
  Only the reviewed document determines the final rules.
- Submit the same fields to `POST /api/regex-patterns/import/apply` with the
  preview's `token` and an array of individually approved `confirmations`
  such as `["provider:8"]`. Conflicts with reason `unknown` cannot be approved.
  In replace mode include the integer `confirm_replace` equal to
  `counts.deleted`, or zero if absent. A boolean is invalid.
- Invalid input or a missing replacement confirmation returns HTTP 400.
  Unresolved identities and stale previews return HTTP 409. An unavailable
  or incomplete inventory returns HTTP 503. Recheck before retrying.
  All rule changes and global settings commit in a single transaction.

### Direct import compatibility

`POST /api/regex-patterns/import` still takes the unwrapped file, replaces all
existing channel rules and returns `message` and `pattern_count`. This endpoint
does not provide interactive review or require a preview token. Sending an
older file directly accepts the supplied IDs when identity labels are absent.
The `regex` string list and channel-level `m3u_accounts` remain supported.

Validation is stricter on this route too. Empty files, empty channel maps,
invalid expressions, unsafe nested quantifiers, conflicting rule lists,
duplicate JSON keys, malformed fields, unknown IDs, contradictory identity
metadata and incomplete live inventories are rejected before writing. A
configuration with zero rules needs an explicit `match_by_tvg_id` flag.
Use the reviewed endpoints to confirm a deliberate rename. Browser requests
to transfer endpoints must originate from the StreamFlow UI's origin.
