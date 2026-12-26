# Automation

## How it works

StreamFlow runs a three-step pipeline on each channel according to its assigned schedule:

1. **M3U Update** — Refresh playlists from configured M3U providers in Dispatcharr
2. **Stream Matching** — Assign streams from the refreshed playlists to the channel via regex / TVG-ID
3. **Stream Checking** — Test each stream with ffmpeg, score by quality, reorder

Each step is independently enabled inside an **Automation Profile**. Which profile applies to a channel, and when it runs, is controlled by **Automation Periods**.

A channel only participates in automation if it has at least one period assigned. Channels without a period assignment are never touched.

## Dispatcharr inventory updates

With a UDI refresh schedule configured, StreamFlow checks for added and removed
channels and streams between full refreshes. The check needs both ID lists from
Dispatcharr. If records are missing, StreamFlow requests only those IDs one more
time. It accepts a concurrent deletion only when a fresh inventory confirms the
exact change. Older servers may omit hidden channels, so StreamFlow still looks
up channels it has hidden individually.

If the update remains uncertain, the dashboard shows a warning and the age of
the last successful inventory check. StreamFlow keeps the previous cache and
tries again on the next eligible tick. Open **Dashboard → System and maintenance
→ Dispatcharr cache → Reload UDI** for an immediate full refresh. A successful
inventory check clears the warning. Field edits and assignment changes still
require a full refresh.

---

## Automation Profiles

Open **Settings → Automation → Profiles**. Choose **Edit** beside a profile to
open **Playlist Updating**, **Stream Matching**, **Stream Checking** or
**Channel Visibility**. Each card opens its panel even if the feature is
disabled. Use the switch inside the panel to change its state. Switching
panels keeps your edits until you save or cancel.

Expand **Assigned channels** above the name to review the current channel list.
A channel appears once with each assignment beneath it. Direct assignments
override group assignments of the same kind or period. Disabled periods are
marked. This preview shows saved links, including EPG overrides. The period
schedule, priority and enabled settings still determine which profile runs.
Use **Refresh** to check for changes made in another session.

**Duplicate** opens a new draft with the source settings. Saving creates a
new profile ID without channel, group, period or EPG assignments. To review
two saved profiles side by side, open **Compare profiles** and choose each
one by name and ID. Clear **Only show differences** to see matching settings.
Provider IDs and priority lists keep their order. A missing setting may use
a default, so this is a comparison of saved values only.

The following examples show the corresponding profile settings.

### `m3u_update`

```json
{
  "enabled": true,
  "playlists": []
}
```

- `enabled` — run the M3U refresh step
- `playlists` — list of playlist IDs to update (empty = all)

### Playlist refresh protection

If Dispatcharr may have accepted a refresh start but its HTTP reply is lost,
StreamFlow stores that uncertainty in its database before allowing any further
start. The protection survives restarts and applies to automatic, manual,
single-channel and bulk refresh requests for the same Dispatcharr account.
Other accounts can still refresh. A failed run can remain due without sending
another POST for the protected account.

Inspect unresolved starts under **Settings → Run Policy → Playlist refresh
protection**. Select **Reload refresh status** to read the current account
status directly from Dispatcharr. A successful or idle live-import status does
not establish completion of the separately queued VOD work in Dispatcharr 0.33.

After verifying in Dispatcharr that both the live import and any VOD tasks have
finished or stopped, select the confirmation checkbox and **Allow future
refreshes**. This removes protection for that specific start; it does not trigger
a refresh. The action is rejected while a current start request may still be
in flight, Dispatcharr reports a busy account, its status is unavailable, or
the displayed attempt has changed. Protection does not expire automatically.

The HTTP start acknowledgement still has a 30-second timeout (backend-only).
Refresh-completion monitoring has a separate timeout; increasing that wait or
switching **Settings → Run Policy → Automation Run Policy → Retry failed M3U
providers** off does not resolve an ambiguous start. To let Dispatcharr own the
schedule while investigating, disable **Settings → Automation → Profiles → edit profile →
Playlist Updating** for the affected profile.

### `stream_matching`

```json
{
  "enabled": true,
  "validate_existing_streams": false,
  "preserve_custom_streams": false
}
```

- `enabled` — run the stream matching step
- `validate_existing_streams` — when `true`, remove streams currently assigned to the channel if they no longer match any of the channel's patterns
- `preserve_custom_streams` — when `true`, custom streams (`is_custom`), such as a fallback stream added by a Dispatcharr plugin, are never removed by validation or by the stream checker (dead-stream removal, stream limit and quality reordering). They are kept at the end of the channel's stream list

### `stream_checking`

```json
{
  "enabled": true,
  "allow_revive": false,
  "check_all_streams": false,
  "stream_limit": 0,
  "min_resolution": null,
  "min_fps": 0,
  "min_bitrate": 0,
  "require_hdr": "any",
  "blank_check_enabled": false,
  "m3u_priority": [],
  "m3u_priority_mode": "absolute",
  "grace_period": false
}
```

| Field               | Description                                                           |
| ------------------- | --------------------------------------------------------------------- |
| `allow_revive`      | Re-add streams that were previously marked dead if they pass checking |
| `check_all_streams` | Check every stream on the channel, not just the top one               |
| `stream_limit`      | Max streams to check per channel (0 = no limit)                       |
| `min_resolution`    | Discard streams below this resolution (e.g. `"720p"`)                 |
| `min_fps`           | Discard streams below this FPS                                        |
| `min_bitrate`       | Discard streams below this bitrate (kbps)                             |
| `require_hdr`       | `"any"` / `"hdr"` / `"sdr"`                                           |
| `blank_check_enabled` | Run blank-screen detection during the quality probe                 |
| `require_audio_track` | Mark streams low quality when the probe finds video but no audio track (default `false`) |
| `silent_audio_check_enabled` | Decode all audio tracks during normal quality checks (default `false`) |
| `silent_audio_noise_db` | Quiet level in dB, integer −90 to −20 (default −50) |
| `silent_audio_min_duration_seconds` | Minimum continuous quiet interval, 1–120 whole seconds (default 10) |
| `silent_audio_ratio_threshold` | Required share on every track, 0.01–1 (default 0.9, shown as 90% in the UI) |
| `silent_audio_confirmations` | Required consecutive fresh measurements, integer 1–10 (default 2) |
| `silent_audio_action` | [Silent audio policy](stream-checking.md#silent-audio) with `report_only` (default), `demote`, or `remove`. The last option can remove confirmed streams even when general dead stream removal is disabled. |
| `audio_health_enabled` | Enable [Audio health](stream-checking.md#audio-health) reports during fresh Quality Checks (default `false`) |
| `audio_health_stereo_enabled` | Check stereo tracks for a silent left or right channel (default `true` when Audio health is on) |
| `audio_health_levels_enabled` | Report mean and peak levels in dBFS (default `true` when Audio health is on) |
| `audio_health_lufs_enabled` | Also report integrated sample loudness in LUFS (default `false`) |
| `m3u_priority`      | Ordered list of M3U account IDs; earlier IDs have higher playlist rank |
| `m3u_priority_mode` | Stream ordering mode: `"absolute"`, `"same_resolution"`, `"playlist_score"`, `"score_playlist"`, `"equal"`, or `"quality"` |
| `grace_period`      | If `true`, skip recently-checked streams within the grace window      |

Priority modes:

- `absolute`: playlist rank first, then resolution, then score.
- `same_resolution`: resolution first, then playlist rank, then score.
- `playlist_score`: playlist rank first, then score within the same playlist.
- `score_playlist`: score first; playlist rank only breaks equal-score ties.
- `equal`: resolution and score only; playlist rank is ignored.
- `quality`: score only; playlist rank and resolution tier are ignored.

### Optional check policies on dev

Open **Settings → Automation → Profiles**, edit a profile and choose
**Advanced → Stream Checking**. Both policies are off until enabled and saved.
Basic uses the same profile. A link from search can reveal Advanced for this visit.

**Adaptive check intervals** requires **Check All Streams in Channel**. On a
regular scheduled Full Check a backup with two healthy measurements can reuse
its last result. The first eligible source, new or changed sources and problem
sources stay on the ordinary schedule. The optional two-hour grace period
still applies until a deadline is due. Reusing an observation never renews it.

- **Maximum age for stable sources** defaults to 12 hours (3–72).
- **Complete check interval** defaults to 24 hours (6–168) and must be at least as long as the maximum age.

The next eligible scheduled check picks up due measurements. The policy does
not start extra jobs or override viewer protection or capacity limits. Manual
Full Checks bypass the adaptive rule. Targeted checks keep their own behavior.

**Stream reliability** can reduce a score based on measured defects. Use
**Open score preview**, select channels and choose **Preview reliability** to
compare the draft with this rule off and on. Leave the switch off to experiment.
The history covers up to 64 Full Check and batch reports in the last seven days.
The default minimum is five usable measurements (5–30). Below that minimum
the score stays unchanged. Skips, suspected outages and possible event
placeholders are excluded. A quality failure needs healthy measurements from
the same account to count against a source.

The maximum deduction defaults to 10% (0–25%). For example, two defects in
ten checks reduce a score of 1.00 to 0.98 with the default weight and no playback
data. If at least 600 seconds and 60 playback samples are available, playback
and check history contribute equally. If Playback Stability already contributes
to the quality score, this rule uses check history alone.

API clients can supply these optional fields inside `stream_checking`.
Weights are fractions. Send the entire interval object when changing it.

```json
{
  "adaptive_intervals": {"enabled": false, "stable_hours": 12, "full_hours": 24},
  "reliability_enabled": false,
  "reliability_min_checks": 5,
  "reliability_weight": 0.1
}
```

### `scoring_weights`

Controls how quality dimensions are weighted when scoring streams. Values should sum to 1.0.

```json
{
  "bitrate": 0.35,
  "resolution": 0.30,
  "fps": 0.15,
  "codec": 0.10,
  "hdr": 0.10,
  "prefer_h265": true
}
```

Open **Settings ? Profiles**, edit a profile and choose **Stream Checking ? Stream Quality Scoring**.
**Apply sports preset** sets the FPS, resolution, bitrate and codec weights to 40%, 35%, 15% and 10%.
It sets the full-points targets to 50 fps and 8000 kbps, gives AV1 full codec points and sets the HDR weight to zero.
You can edit these values before saving. Choose **M3U Priority Settings ? Priority Mode ? Score Only** to rank directly by the resulting score.

**Measure and score video startup time** opens one additional connection within the existing provider slot.
It measures milliseconds from launching FFmpeg to receiving its first decoded video frame.
The default target is 3000 ms. Below the target the score is unchanged. Above it the score is multiplied by
`1 - 0.25 ? (1 - target / measured time)`. A missing measurement has no effect on the score.

Expand a measured score in **Stream Checker**, **Changelog** or **Teamarr Preflight** for its components and sort order.
Bits per pixel per frame uses the measured stream bitrate divided by width, height and frame rate.
It is a diagnostic for comparing measurements. It does not determine sharpness or identify an upscale.

---

## Automation Periods

Periods define **when** to run. They have no profile attached; the profile is specified per-channel when assigning.

```json
{
  "id": "...",
  "name": "Every 2 hours",
  "schedule": {
    "type": "interval",
    "value": 120
  }
}
```

### Schedule types

**Interval** — runs every N minutes:

```json
{ "type": "interval", "value": 120 }
```

**Cron** — runs on a cron expression:

```json
{ "type": "cron", "value": "0 */4 * * *" }
```

### Catch-up policies

Automatic scheduler passes handle only the highest-priority due period by default.
Enable `Run all due periods` in Settings -> Run Policy -> Automation Run Policy
when missed periods should catch up together after downtime.

Use `Catch-up cap` with that option to bound load. A cap of `0` means unlimited
only when `Run all due periods` is enabled. Manual forced runs are not limited by
these automatic-run policies.

---

## Channel Period Assignments

Each channel can have multiple periods, each with a different profile:

```json
"channel_period_assignments": {
  "42": {
    "<period-id-1>": "<profile-id-a>",
    "<period-id-2>": "<profile-id-b>"
  }
}
```

Configured from the UI under **Scheduling → Channels**.

Each scheduled run matches, validates, and checks channels assigned to the periods selected for that run. If several selected periods include the same channel, StreamFlow uses the highest-priority one that enables each phase. For example, the quality check uses the stream limit and ordering from the period selected for checking. Equal priorities are resolved by the lower period ID.

---

## EPG Scheduling

StreamFlow can pull EPG data from Dispatcharr and create one-time scheduled checks triggered by program start times. Configured in the Scheduling page under **Auto-Create Rules**.

EPG data is refreshed at the interval configured in the scheduling service (`epg_refresh_interval_minutes`, default 60 minutes).

---

## Global Action

Triggers an immediate full cycle (M3U update → match → check) across all channels, bypassing the grace period. Available as a button in the Stream Checker page, and can also be scheduled via cron.

## Quality check timings in the Changelog

Open an automation run in **Changelog** and expand **Quality check timings**.
The card appears when the run contains timing samples. Planned and retained
counts require complete data for the corresponding phase. A measured stream
can be omitted from the final ranking. Cached measurements do not count as
fresh probes. A capacity skip can keep a previously ranked stream.

Expand **Quality Check** under a channel to see why StreamFlow skipped
sources. A cached score retained after a capacity timeout is marked
**Cached** in the results. Reusing the score leaves the last measurement
timestamp unchanged. For checks limited to new assignments, only the
selected sources count as skipped. Other streams can still appear in the
ranking with their cached scores.

For each stream the report combines initial and bitrate-recheck time in the
same phase. P95 uses nearest rank, ceil(n * 0.95), sorted by duration. The peak per
channel is the highest number of simultaneous initial analyses in one
channel batch. It excludes later bitrate rechecks, loop probes and other channels. Waiting before a worker starts is separate from admission time.
Capacity waits overlap across workers. Summing them does not predict elapsed
time saved. The largest wait for each of the top five channels helps identify
representative checks. Compare elapsed run duration, coverage, retries, and
viewer interruptions under the same profiles before changing concurrency.
