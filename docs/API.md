# API Reference

Base URL: `http://<host>:<port>/api`

Versioned aliases are available for selected endpoints under `/api/v1`. All
endpoints return JSON unless the route explicitly serves an image or stream.
Errors return `{ "error": "<message>" }` with an appropriate HTTP status code.

API routes are protected by a lightweight in-memory rate limiter by default:

- `API_RATE_LIMIT_ENABLED` (default: `true`)
- `API_RATE_LIMIT_MAX_REQUESTS` (default: `240`)
- `API_RATE_LIMIT_WINDOW_SECONDS` (default: `60`)
- `API_RATE_LIMIT_MAX_BUCKETS` (default: `4096`)
- `STREAMFLOW_TRUSTED_PROXY_CIDRS` (default: empty)

`X-Forwarded-For` is ignored unless the direct peer belongs to a configured
trusted proxy network. StreamFlow does not currently provide its own UI/API
login. Treat the API as a trusted-LAN-only control plane and do not expose it
directly to the internet. Adding a StreamFlow authentication boundary is a
separate compatibility decision.

Dispatcharr and Shadow watcher secrets can be supplied without saving them in
StreamFlow configuration files:

- `DISPATCHARR_API_KEY_FILE` or `DISPATCHARR_API_KEY`
- `DISPATCHARR_PASS_FILE` or `DISPATCHARR_PASS`
- `SHADOW_WATCHER_API_KEY_FILE` or `SHADOW_WATCHER_API_KEY`
- `OPENSTREAM_API_KEY_FILE` or `OPENSTREAM_API_KEY` (the key OpenStream monitoring
  sessions send to OpenStream's `/api`; also settable in Settings → Connections)

The `*_FILE` source takes precedence and fails closed if it cannot be read. API
responses report only whether a secret is configured and never return its value.

OpenStream monitoring configuration:

- `GET /api/openstream/config`: `{has_api_key, api_key_managed_externally, test_url}`
- `PUT /api/openstream/config`: `{api_key?, test_url?, clear_api_key?}`. An empty
  `api_key` keeps the saved key.
- `POST /api/openstream/test-connection`: `{test_url?, api_key?}`, which fall back to
  the saved values. It reads OpenStream's `/api/fleet` with the key.

---

## Playback Stability

`GET /api/playback-stability/status` returns the latest 200 valid sources at most.
Use `POST /api/playback-stability/history` to query the full retained history.
This read-only request takes a JSON object so search terms stay out of URLs.
An empty object selects the first page in most recent order.

| Field | Default | Accepted values |
|---|---|---|
| `search` | `""` | Up to 160 characters. Case-insensitive substring of the source name or provider label, including the account ID. |
| `sort` | `recent` | `recent`, `stream_name`, `provider`, `started_at`, `observed_seconds`, `stalled_seconds`, `failovers`, `score` |
| `order` | `desc` | `asc` or `desc` |
| `page` | `1` | Positive integer, clamped to the last available page. |

The response includes the status fields, `total_streams` before filtering,
`matched_streams` after filtering, `page`, `page_size` (50) and the selected
`streams`. Sources without enough evidence for a score sort last by stability.
Invalid fields and values return HTTP 400.

Both endpoints report `started_at` in Unix seconds for the most recently
observed Dispatcharr proxy session on each source. A source switch within
that session keeps its original start time. If two sessions were observed
on the same poll, the later start wins. Older records with no start time
return `null` and sort last in either direction when sorting by `started_at`.
The default `recent` order still uses `last_seen`.

## Health

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/health` | Process and HTTP liveness |
| GET | `/api/v1/health` | Versioned liveness alias |
| GET | `/api/readiness` | Database, schema, configuration, UDI, and service readiness |
| GET | `/api/v1/readiness` | Versioned readiness alias |
| GET | `/api/version` | Application version |

---

## Channels

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/channels` | List channels with profile assignments |
| GET | `/api/v1/channels` | Versioned channel-list alias |
| GET | `/api/channels/groups` | List channel groups |
| GET | `/api/channels/<channel_id>/stats` | Stream count, dead streams, resolution, and bitrate |
| GET | `/api/channels/<int:channel_id>/details` | Cached inventory, matching rules and seven recent channel reports. Pass `run_id` to include and select a particular saved check. An unavailable selection returns 404. |
| GET | `/api/v1/channels/<channel_id>/stats` | Versioned channel-stats alias |
| GET | `/api/channels/logos/<logo_id>` | Logo metadata |
| GET | `/api/channels/logos/<logo_id>/cache` | Cached logo image |
| POST | `/api/channels/<channel_id>/match-settings` | Update channel match settings |

---

## Regex Patterns

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/regex-patterns` | List regex patterns |
| GET | `/api/v1/regex-patterns` | Versioned listing alias |
| POST | `/api/regex-patterns` | Add or update channel patterns |
| POST | `/api/v1/regex-patterns` | Versioned add/update alias |
| DELETE | `/api/regex-patterns/<channel_id>` | Delete channel patterns |
| DELETE | `/api/v1/regex-patterns/<channel_id>` | Versioned delete alias |
| POST | `/api/regex-patterns/bulk` | Add patterns to multiple channels |
| POST | `/api/v1/regex-patterns/bulk` | Versioned bulk alias |
| GET | `/api/regex-patterns/global-settings` | Read global matching settings |
| PUT | `/api/regex-patterns/global-settings` | Update global matching settings |
| GET | `/api/regex-patterns/export` | Original channel rules and global settings. Add `?inventory=1` to include current channel UUIDs and provider identity information. |
| POST | `/api/regex-patterns/import/preview` | Validate a file, check live identities and return changes |
| POST | `/api/regex-patterns/import/apply` | Verify a preview again and commit the entire change |
| POST | `/api/regex-patterns/import` | Legacy direct full replacement. See [regex transfers](regex-transfers.md) for stricter validation and migration |

---

## Automation

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET, PUT | `/api/settings/automation/global` | Global run policy including `auto_resume_full_check` (boolean, default true) |
| GET | `/api/automation/status` | Current automation and scheduler state including `run_status.auto_resume_pending` |
| POST | `/api/automation/pause-run` | Request a [maintenance pause](full-check-maintenance.md) or keep a run paused while automatic recovery is pending |
| POST | `/api/automation/resume-run` | Continue a saved Full Check after validation |
| POST | `/api/automation/discard-run` | Discard the paused run with the specified ID |
| POST | `/api/automation/start` | Start the automation service |
| POST | `/api/automation/stop` | Stop the automation service |
| POST | `/api/automation/abort-run` | Abort the active run cleanly |
| POST | `/api/automation/trigger` | Trigger a configured automation run |
| GET | `/api/automation/run-actions` | Read [approved action aliases, profile steps and recent outcomes](run-actions.md) |
| GET | `/api/automation/config` | Read global automation configuration |
| PUT | `/api/automation/config` | Update global automation configuration |
| GET | `/api/automation/profiles` | List profiles |
| POST | `/api/automation/profiles` | Create a profile |
| GET | `/api/automation/profiles/<profile_id>` | Read a profile |
| GET | `/api/automation/profiles/<profile_id>/impact` | Preview channel assignments affected by editing this profile |
| GET | `/api/dashboard/results` | Read the latest saved check summary or pass its numeric `run_id`, a `category` and a `page` for details |
| GET | `/api/automation/score-preview/channels` | List cached channel IDs and names available for scoring preview |
| POST | `/api/automation/score-preview` | Replay saved scoring inputs without starting a check. Send `channel_ids` (1–20), optional `run_id`, `profile_id` and a `draft` containing `stream_checking` and `scoring_weights`. To compare reliability off and on, include `reliability_preview: true` with a draft and omit `run_id`. |
| PUT | `/api/automation/profiles/<profile_id>` | Update a profile. Omitted fields in `stream_checking` are preserved. Supplied maps such as `provider_overrides` are replaced as a whole. |
| DELETE | `/api/automation/profiles/<profile_id>` | Delete a profile |
| GET | `/api/automation/periods` | List periods |
| POST | `/api/automation/periods` | Create a period |
| GET | `/api/automation/periods/<period_id>` | Read a period |
| PUT | `/api/automation/periods/<period_id>` | Update a period |
| DELETE | `/api/automation/periods/<period_id>` | Delete a period |
| POST | `/api/automation/periods/<period_id>/assign-channels` | Assign channels to a period |
| POST | `/api/automation/periods/<period_id>/remove-channels` | Remove channels from a period |
| GET | `/api/automation/periods/<period_id>/channels` | List period channels |
| POST | `/api/automation/assign/channels` | Assign a profile to channels |
| POST | `/api/automation/assign/groups` | Assign a profile to groups |

---

## Stream Checker

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/stream-checker/status` | Current checker state and statistics |
| POST | `/api/stream-checker/start` | Start queued checks |
| POST | `/api/stream-checker/stop` | Stop active checks |
| GET | `/api/stream-checker/queue` | Read the check queue |
| POST | `/api/stream-checker/queue/clear` | Clear queued work |
| GET | `/api/stream-checker/config` | Read Stream Checker configuration |
| PUT | `/api/stream-checker/config` | Update Stream Checker configuration |
| GET | `/api/stream-checker/hardware-status` | Effective FFmpeg and hardware status |
| POST | `/api/stream-checker/check-channel` | Check one channel |
| POST | `/api/stream-checker/check-stream` | Check one Dispatcharr stream by ID or reference |
| POST | `/api/stream-checker/streams/<int:stream_id>/check` | Check one stream by path ID |
| GET | `/api/stream-checker/streams/<int:stream_id>/last-quality-stats` | Read the latest persisted quality result |

Single-stream checks accept `stream_id`, `id`, `stream_reference`, or
`stream_ref`. They can measure an unassigned Dispatcharr stream while regex
rules are being prepared. A check still consumes provider and analysis capacity.

---

## Shadow Monitor

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/shadow-blank-monitor/config` | Read Continuous Monitoring configuration |
| PUT | `/api/shadow-blank-monitor/config` | Update Continuous Monitoring configuration |
| GET | `/api/shadow-blank-monitor/status` | Viewer, probe, switch, cooldown, and decision state |
| POST | `/api/shadow-blank-monitor/start` | Start Continuous Monitoring |
| POST | `/api/shadow-blank-monitor/stop` | Stop monitoring and release probes |
| POST | `/api/shadow-blank-monitor/run-once` | Run one discovery cycle |
| POST | `/api/shadow-blank-monitor/offline-image/learn` | Learn an offline-image reference |

`GET /api/shadow-blank-monitor/config` returns a persistent, monotonically
increasing `config_revision`. Send it back as `expected_config_revision` (or as
the unchanged `config_revision` field from the GET response) on PUT. A stale
precondition returns HTTP `409` with code `shadow_config_revision_conflict` and
a redacted current configuration. `included_channel_ids` and
`included_channel_uuids` provide an explicit monitor allowlist; both empty means
all active viewer channels, and exclusions always take precedence.

`max_concurrent_watchers` sets the number of channels Shadow Monitor can
watch at once (1–10, default 2). Multiple viewers on a channel share a slot.
`GET /api/shadow-blank-monitor/status` returns the saved limit, the admitted
channels in `watched_channels`, and the last scan's
`watcher_limit_skipped_count` and `watcher_limit_skipped_channels`.
Each skipped entry contains `channel_id`, `channel_ref` and `channel_name`.
Only eligible channels with real viewers count toward this warning.
Channels outside Monitor Scope are reported separately in `excluded_active_channels`.

---

## Teamarr Preflight

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/teamarr-preflight/config` | Read Preflight configuration |
| PUT | `/api/teamarr-preflight/config` | Update Preflight configuration |
| GET | `/api/teamarr-preflight/status` | Candidate, queue, scan, and error state |
| POST | `/api/teamarr-preflight/start` | Start the background service |
| POST | `/api/teamarr-preflight/stop` | Stop and cancel pending work |
| POST | `/api/teamarr-preflight/run-once` | Scan candidates and queue currently due checks |
| POST | `/api/teamarr-preflight/events/force-check` | Force one selected event or team check |

---

## Stream Monitoring

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/stream-sessions` | List sessions |
| POST | `/api/stream-sessions` | Create a session |
| GET | `/api/stream-sessions/<session_id>` | Read a session |
| POST | `/api/stream-sessions/<session_id>/start` | Start a session |
| POST | `/api/stream-sessions/<session_id>/stop` | Stop a session |
| DELETE | `/api/stream-sessions/<session_id>` | Delete an inactive session |
| GET | `/api/stream-sessions/<session_id>/alive-screenshots` | List current alive screenshots |

---

## Scheduling

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/scheduling/config` | Read scheduling configuration |
| PUT | `/api/scheduling/config` | Update scheduling configuration |
| GET | `/api/scheduling/epg/grid` | Read the EPG grid |
| GET | `/api/scheduling/events` | List scheduled events |
| POST | `/api/scheduling/events` | Create an event |
| DELETE | `/api/scheduling/events/<event_id>` | Delete an event |
| GET | `/api/scheduling/auto-create-rules` | List auto-create rules |
| POST | `/api/scheduling/auto-create-rules` | Create an auto-create rule |
| PUT | `/api/scheduling/auto-create-rules/<rule_id>` | Update an auto-create rule |
| DELETE | `/api/scheduling/auto-create-rules/<rule_id>` | Delete an auto-create rule |

---

## Dispatcharr Cache / UDI

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/dispatcharr/access-status` | Local pause, reason and cooldown. Add `?notifications=1` for the bell's check and warning summaries |
| GET | `/api/dispatcharr/initialization-status` | Cache initialization progress |
| POST | `/api/dispatcharr/initialize-udi` | Initialize or rebuild the cache |
| GET | `/api/scheduling/udi-refresh/status` | Scheduled UDI worker status |
| POST | `/api/scheduling/udi-refresh/trigger` | Trigger the configured UDI refresh path |

---

On `dev`, the optional `notifications` object contains `runs` (up to 20 saved
check IDs with kind, outcome and report time) and `warnings` (latest incident
per kind with first and last observation times and count). Times in `at` and
`first` are Unix milliseconds. A `null` runs field means history was unavailable.
This request reads local state and does not probe Dispatcharr or mark entries
as read. Each process reuses only the latest set of check summaries. New and
pruned reports invalidate it at the next poll. The summary expires after five
minutes even if IDs and counts are unchanged. Warnings and access state are
read on every poll. See [Notifications](CHECK_RESULTS.md#notifications-on-dev).

## Changelog and Dead Streams

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/changelog` | Recent retained changelog entries |
| GET | `/api/analytics/recommendations` | Inspect recorded issues and suggested settings. This read-only summary never runs checks or applies changes. |
| GET | `/api/changelog/compare` | Compare saved checks by `run_id` and optional `baseline_id`, or use `scope=range` with UTC dates `from` and `to` (up to 31 days). Filter by `provider_id`, `channel_id`, `profile_id`, `category`, `change` and `page`. |
| GET | `/api/analytics/providers` | Provider counters for `days=7` or `days=30` in UTC. Filter run rows by `provider_id`, optional `compare_id`, `date`, `issue`, `run_id` and `page`. Check observed days and metric sample counts before comparing. |
| GET | `/api/changelog/<int:run_id>/export` | Export one run as JSON |
| GET | `/api/dead-streams` | List tracked dead streams |
| GET | `/api/dead-streams/export` | Export tracked dead streams |
| POST | `/api/dead-streams/revive` | Mark selected streams for revival |
| POST | `/api/dead-streams/clear` | Clear tracked dead streams |

---

## Telemetry

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/telemetry/global` | Runs retained during the last seven days |
| GET | `/api/telemetry/providers` | Provider quality and availability summary |
| GET | `/api/telemetry/channels/list` | Channels with retained telemetry |
| GET | `/api/telemetry/channels/<int:channel_id>` | Retained history for one channel |

Provider telemetry uses `availability_percentage`. The misspelled V7 field
`availability_pecentage` remains temporarily available with the same value for
compatibility.
