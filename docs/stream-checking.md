# Stream Checking

## Overview

Stream checking is the third step of the automation pipeline. It uses ffmpeg to analyze each stream, scores based on quality dimensions, and reorders streams so the best one is at the top of the channel in Dispatcharr.

---

## Provider overrides

Open **Settings ? Profiles ? Edit profile ? Stream Checking ? Provider Overrides**.
Select one or more accounts, choose a mode, click **Apply to selection**, then
**Save Changes**. All sources can share one profile and one schedule. The same
rules apply to scheduled checks, manual channel checks and Teamarr preflight,
even when a channel has streams from several accounts.

- **Standard** removes the exception and uses the shared settings.
- **Basic** samples 15 seconds for availability, resolution, frame rate, bitrate
  and codecs. It skips black screens, frozen pictures, silence detection, audio health and the
  audio track requirement. The shared bitrate recheck policy still applies.
- **Custom** lets each switch inherit its current setting or turn on or off.
  Leave the sample length, timeout and retry count empty to inherit them.
  Choose CPU only or the configured accelerator for individual accounts.
  A serial bitrate recheck uses the same duration and timeout without repeating
  visual or audio analysis. The initial bitrate measurement and its recheck
  copy video packets. They do not start a second copy when hardware fallback
  is enabled. Video decoding for visual checks still uses the selected device.

Assignments follow Dispatcharr M3U account IDs. Renaming a provider keeps its
settings. New accounts inherit Standard. Remove unavailable entries in the
editor. A changed Dispatcharr endpoint disables existing assignments until
you clear and reassign them. If you rebuild an instance at the same address,
review the IDs before running the profile.

Provider capacity, viewer priority and ranking rules still apply. Expand the
check mode in **Stream Checker** progress or **Changelog** stream details for
the target, measured media duration when available, skipped checks, retries,
capacity wait and phase timings. Analysis time includes retries and overlapping
work. The phase times do not add up to a total. A changed measurement invalidates
the affected source's grace-period evidence. Older history has no timing badge.

## Quality checking

Quality probes accept HTTP, HTTPS, RTMP, RTMPS, RTSP and RTSPS sources, including
RTSP cable tuners. Provider profile URL rewrites use the same protocol rules.
The default identity rewrite (`^(.*)$` to `$1`) preserves the configured source
URL and query parameters. Alternate profiles still require their own changed
route, and provider/profile capacity limits apply to these probes as usual.
This is automatic backend behavior; no additional StreamFlow setting is needed.
RTSP probes allow at least 60 seconds of startup buffer in addition to the
configured timeout, media measurement window and completion headroom. Larger
configured startup buffers are preserved. This minimum is backend-only and also
applies to visual/bitrate retries and metadata fallback; HTTP timing is unchanged.

Each stream is analyzed by spawning a short ffmpeg probe session. Extracted metrics:

- Bitrate (kbps)
- Resolution (width × height)
- FPS
- Codec (H.264, H.265/HEVC, AV1, etc.)
- HDR (detected from ffmpeg stderr: pixel format, color space, primaries, transfer function)
- Blank-screen status (optional; parsed from ffmpeg `blackdetect` output)
- Error presence (dropped frames, decode errors)

---

## Missing bitrate and recheck

When an initial probe proves that a stream is playable but cannot measure its
current bitrate, StreamFlow does not reuse an older bitrate as the current
measurement. After all initial probes for that channel finish, the affected
streams receive a lightweight bitrate-only recheck one at a time, in stable
stream order, before the next channel starts.

The recheck uses the configured probe timing and existing provider, profile,
and global capacity limits. It does not repeat blank/freeze decoding, and a
failed recheck does not turn the playable stream into a dead stream or erase
the initial visual evidence. If the retry succeeds, the recovered value becomes
the current bitrate. If it still cannot be measured, the current result stays
`N/A` with `Bitrate unavailable after recheck`; any older stored bitrate remains
ranking-only evidence.

This is automatic backend behavior, not a user setting. Current activity is
visible at `Stream Checker -> Current Progress (active run) -> Stream Progress
Tracking -> Status -> Bitrate Recheck`; completed evidence is under `Changelog
-> Action filter: Automation Runs -> Automation Period (expand) -> <channel> ->
Quality Check (expand) -> Analyzed Streams -> Reason`.

---

## Scoring

StreamFlow adds the points from each weighted dimension. Configure the
weights at `Settings -> Automation -> Profiles -> Edit profile -> Stream Checking -> Stream Quality Scoring`.
The corresponding profile object is `scoring_weights`.

| Dimension | New profile in the editor | API fallback for a missing weight |
| --------- | ------------------------- | --------------------------------- |
| Bitrate | 0.40 | 0.35 |
| Resolution | 0.35 | 0.30 |
| FPS | 0.15 | 0.15 |
| Video codec | 0.10 | 0.10 |
| HDR | 0.10 | 0.10 |
| Audio codec | 0 | 0 |

Profiles without a `scoring_weights` object use the global scoring settings.

### Audio codec bonuses

Under `Settings -> Automation -> Profiles -> Edit profile -> Stream Checking -> Stream Quality Scoring -> Audio codec bonuses`,
set a value from 0 to 1 for each preferred format. All start at zero.
For example, set E-AC-3 to `0.05` and AC-3 to `0.02`. A stream with a base
score of 0.80 then earns 0.85 with E-AC-3 or 0.82 with AC-3 before any
playback stability or startup adjustments. Bonuses can raise a score above 1.
**Reset bonuses** clears only the audio preferences.

The existing input probe selects the first audio track marked as default,
otherwise the first track with an identified codec, otherwise the first audio
track. A detected track with an unlisted or unknown codec uses **Other / unknown codec**.
A missing track earns no bonus. The **Require an audio track** rule and
confirmed silence actions still apply. A failed quality check always scores zero.

Cached checks use the stored codec and current bonuses. Run a fresh check for
older multi-track results to update the selected track. Codec scoring opens no
extra connection. Expand the score in Stream Checker, the Changelog or Teamarr
preflight details to see the contribution when bonuses are enabled.

The profile API stores nonzero values in `scoring_weights.audio_codecs`.
Supported keys are `eac3`, `ac3`, `aac`, `aac_latm`, `mp2`, `mp3`, `ac4`,
`mpegh_3d_audio`, `dts`, `truehd`, `opus`, `vorbis`, `flac`, `alac`, `pcm`
(all `pcm_*` formats), `wma` (all WMA variants) and `other`.

### Stream ordering

Codec points affect the score. The selected ordering determines when it
breaks a tie. Each mode compares the following fields from left to right.

| Profile mode | Sort fields in order |
| ------------ | -------------------- |
| `absolute` | Playlist priority, resolution tier, score |
| `same_resolution` | Resolution tier, playlist priority, score |
| `playlist_score` | Playlist priority, score |
| `score_playlist` | Score, playlist priority |
| `equal` | Resolution tier, score |
| `quality` | Score |

---

## Filters

Before scoring, streams can be discarded based on minimum thresholds. Configure
resolution, FPS, and bitrate at `Settings -> Automation -> Profiles -> Edit profile ->
Stream Checking -> Minimum Quality Requirements`, and blank detection at the
same Stream Checking step under `Check streams for blank screens`.

| Field            | Effect                                                      |
| ---------------- | ----------------------------------------------------------- |
| `min_resolution` | Skip streams below this resolution                          |
| `min_fps`        | Skip streams below this FPS                                 |
| `min_bitrate`    | Skip streams below this bitrate (kbps)                      |
| `blank_check_enabled` | Mark streams dead when most of the probe window is blank |
| `require_audio_track` | Mark streams low quality when the probe finds video but no audio track (off by default) |

In **Settings → Automation → Profiles**, edit a profile, enable the **Stream Checking**
step and select **Require an audio track**. Run a fresh check for streams
measured before this option was available.

The rule uses `audio_stream_present` from FFmpeg or the ffprobe fallback.
A silent track or a track with an unrecognised codec counts as present.
The rule only flags video when a complete measurement confirms the absence
of an audio track. Audio-only streams, inconclusive probes and older stats
without this field do not fail this rule. Cached ranking uses the recorded
result with the currently selected profile. Teamarr preflight requires
positive evidence of audio before reusing a successful check for this profile.

To keep flagged streams at the end of the channel, turn off **Remove Dead
Streams From Channel**. A retained stream can regain its rank when a fresh
check confirms audio has returned, even with **Allow Automatic Revive** off.
If removal is enabled, flagged streams follow the normal removal policy.

Blank and freeze detection use a separate visual probe. They can run
independently of the audio checks.

### Silent audio

Open **Settings → Automation → Profiles → Edit profile → Stream Checking → Detect silent
audio**. This option is off by default. Start with **Report Only** and review
the **Silent audio** column in **Changelog** before changing the action.
Quiet programmes and long pauses can be intentional.

The normal FFmpeg quality probe decodes every audio track from the same
input. This costs CPU. Silence detection normally opens no extra provider
connection. If the optional filter fails to start, StreamFlow can retry the
ordinary check without it. The audio result then remains unknown.

| Profile setting | Default | Effect |
|---|---|---|
| Noise threshold (dB) | −50 | Samples below this level count as quiet. Range −90 to −20. |
| Minimum silence (seconds) | 10 | Count only continuous quiet intervals at least this long. Range 1 to 120. |
| Silent share (%) | 90 | Each track must reach this fraction of the probe window. Range 1 to 100. |
| Confirmations | 2 | Consecutive fresh checks needed to act. Range 1 to 10. |
| Action on confirmed silence | Report Only | Record results, move a stream down or remove it from this channel. |

The reported duration and share come from the least silent track. One
audible track can prevent a match. Missing audio, incomplete decoding or
a window shorter than **Minimum silence** cannot confirm silence. A fresh
inconclusive or audible measurement resets the count. Changing the profile,
source URL or silence policy starts a new count. Cached scores and retries
within one check cannot add confirmations. Use a fresh check to confirm
recovery. Automatic Teamarr preflight skips measurement reuse while this
option is active.

**Report Only** leaves the ordinary score and membership rules in charge.
**Demote** puts confirmed streams behind healthy streams, subject to existing
stream limits. **Remove** is an explicit removal rule even if **Remove Dead
Streams From Channel** is off. To allow recovery after removal, enable
**Allow Automatic Revive** and make sure matching can find the source again.
With the removal policy active, recovery requires a fresh measurement that
clears the silence condition. A missing track does not prove recovery.

### Audio health

Open **Settings → Automation → Profiles**, choose the pencil next to a profile and open
**Stream Checking → Audio health**. This optional **Report Only** feature is
off by default. It runs independently of **Detect silent audio** and
**Require an audio track**. Warnings have no effect on ranking, silence
confirmations or channel membership.

| Check | Default when enabled | What to look for |
|---|---|---|
| One-sided stereo silence | On | One side stays at or below −50 dBFS for the entire sample and the other peaks above −40 dBFS. Only explicitly identified stereo pairs qualify. |
| Mean and peak levels | On | The highest track mean (RMS) falls below −40 or rises above −9 dBFS, or a sample peak reaches 0 dBFS. A peak warning alone does not establish clipping. |
| Integrated loudness (LUFS) | Off | Measure loudness over the sampled window using EBU R128. This costs extra CPU and gives no warning. A signal below the loudness gate has no LUFS value. |

Review **Audio health** in **Changelog** or the stream row during a Quality
Check. If there are multiple tracks, each level is the highest measured
across tracks. A single stereo pair can trigger a left or right warning.
Listen before making changes because pauses and intentional panning can
affect short samples.

The checks share the normal FFmpeg input and decode each audio track once,
even with silence detection enabled. They need a complete sample of at least
three seconds. Missing audio, uncertain layouts for the stereo check and
incomplete measurements produce no corresponding warnings. A cached score
does not supply a fresh report. A filter startup failure can trigger the
ordinary probe retry without the optional audio filters.

---

## Parallel checking

Configure concurrent checking at `Stream Checker -> Stream Checker Configuration
-> Edit -> Concurrent Checking tab`.

Stream checking runs in a thread pool. The pool size is configurable. Distinct
usable credential-route components represent independent provider credentials
and are enforced separately. Profiles that resolve to the same credential
target, including default aliases, share one component whose capacity is the
strictest finite limit among those aliases. Finite component limits are summed
for the account aggregate; if any distinct component is unlimited
(`max_streams: 0`), the aggregate is unlimited. The M3U account `max_streams`
value is used only as a fallback when the account has no active provider profile
credentials. If active profiles exist but none can provide a usable route for a
stream, that check fails closed instead of falling back to the stored URL.

Every probe URL is resolved while reserving its exact profile and remains bound to that reservation. A default profile may use the stored provider URL; every non-default profile must produce its own valid credential rewrite or the probe fails closed. The Profile Matrix is read-only status/API information; profile limits and credential rewrites are not editable there.

Provider capacity is never inferred from malformed or missing authority. A
missing account/profile inventory or an invalid route ends that probe immediately
with `provider_profile_unavailable`; an unavailable or malformed live proxy-status
usage read is `provider_usage_unavailable` and waits safely until the configured
timeout. Neither condition is treated as zero usage. Inspect `Stream Checker ->
Current Progress (active run) -> Stream Progress Tracking -> Status/reason` or
`GET /api/stream-checker/progress -> streams_detail[].reason_detail|skipped_reason`
before changing limits.

An active upstream can temporarily have no listed clients. It still occupies
a slot. A full account in this state reports `provider_capacity` and uses the
same external wait budget as viewers and Shadow watchers. A viewer interrupting
a probe releases its reservations and lets it try a free sibling immediately.
Further interruptions share the remaining wait budget. A timeout preserves
prior measurements and leaves the stream eligible for the next check.
Waiting for StreamFlow's own checks or global probe slots does not spend this
budget. A local slot release wakes a waiter and all limits are checked again.

Run details include the following per-source `provider_check` fields.

- `queue_s` measures submission to worker start. `wait_s` measures total time
  admitting the worker to a probe, including reservations and repeat attempts.
- `wait_reasons_s` groups failed attempts and delays by reason. Successful
  reservation overhead is included only in the total. `checking_capacity`
  and `global_worker_limit` identify internal contention.
- `preemptions` counts viewer interruptions. `preempted_s` measures discarded
  probe time separately from the final `analysis_s`. Serial bitrate retries
  use the same timing fields prefixed with `recheck_` and `recheck_s` for analysis.
- A cached score retained on timeout carries `from_cache` and
  `provider_limit_skipped` on its row. Unmeasured skips appear in
  `skipped_streams`. Checks omitted from the ranking by profile limits keep
  their timing in `filtered_provider_checks`. Concurrent waits overlap.

The matrix is visible during an active run at `Stream Checker -> Current
Progress (active run) -> Profile Matrix (expand)`; its API source is `GET
/api/stream-checker/progress -> provider_progress[].profile_slots[]`.

Per-stream reservation telemetry is visible at `Stream Checker -> Current
Progress (active run) -> Stream Progress Tracking -> Account` (profile name;
hover for ID and Limit), and at `GET /api/stream-checker/progress ->
streams_detail[].reserved_profile_id|reserved_profile_name|reserved_profile_limit`.
The reported limit is the capacity actually enforced for that reservation; when
profile aliases share one credential route, it is their strict shared-route limit
rather than a looser raw profile value. It contains no probe URL or credentials.
Waiting or viewer-preempted rows clear a released profile; an initial probe and
serial bitrate recheck may therefore show different exact profiles. A completed
live row retains the profile that actually performed its final probe.

Long loop-detection probes use the same account and profile reservations, apply the URL transformation of the profile they actually reserve, and stop without recording a clean result when manual cancellation or real-viewer preemption occurs.

Enable `Check All Streams in Channel` at `Settings -> Automation -> Profiles -> Edit
profile -> Stream Checking` to check every stream on a channel. The profile key
is `check_all_streams`; by default only the currently active (top) stream is
checked.

`Stream Limit per Channel` at `Settings -> Automation -> Profiles -> Edit profile -> Stream
Checking` caps the maximum number of streams checked per channel per run; its
profile key is `stream_limit`.

---

## Dead stream tracking

Streams that fail the active profile's checks receive a score of zero. For example, a 1080p stream below the profile's minimum bitrate ranks behind a 720p stream that passes.

With **Remove Dead Streams From Channel** off, failed streams can fill spare slots after the passing streams. The provider cap still prefers a mix of providers among passing streams. Turning removal on drops failed streams from the channel. Active-viewer protection continues to reserve streams that are in use.

Under **Settings → Automation → Profiles → Edit profile → Stream Checking**, use the two controls independently.

- With **Remove Dead Streams From Channel** off, a stream still assigned to the channel regains normal scoring and ranking as soon as it passes a fresh, complete check. This works with **Allow Automatic Revive** on or off. A cached result or a skipped check cannot clear its previous failure.
- **Allow Automatic Revive** lets Stream Matching reconsider a previously failed source. When removal is on, this option also lets a new successful check clear a tracked failure. A source removed for confirmed silence needs a conclusive check with sound under the silence policy.

For a sports feed that shows a blank picture before kickoff, keep the stream assigned and run another check after the broadcast starts. A check before kickoff cannot predict when the signal will return.

---

## Connectivity guard

Stream checking includes a fail-closed connectivity guard before destructive
quality-check operations. By default, StreamFlow verifies both general internet
reachability and the configured Dispatcharr API before a quality check can mark
streams dead or write a changed stream list back to a channel.

The guard also re-checks connectivity immediately before dead-stream marking and
channel stream updates. If DNS, internet access, the gateway, or the Dispatcharr
API cannot be verified, the quality-check step aborts and leaves channel stream
assignments unchanged.

The guard can be disabled at `Stream Checker -> Stream Checker Configuration ->
Edit -> Safety tab -> Connectivity Guard` or by setting:

```json
{
  "connectivity_guard": {
    "enabled": false
  }
}
```

---

## Stream protection (hysteresis)

StreamFlow distinguishes between streams that are **currently in use** and streams that are idle. Currently active streams receive a longer grace period before being replaced — even if a higher-scoring stream is available — to avoid interrupting live playback. Idle streams are replaced aggressively.

Enable `Respect 2h Grace Period` at `Settings -> Automation -> Profiles -> Edit profile ->
Stream Checking` to enable the grace window for checked streams; its profile key
is `grace_period`.

---

## Concurrent checking

Concurrent stream probes are handled inside the stream checker service with
account-aware limits. Progress is logged periodically during large runs.


## Dispatcharr provider profile permissions

StreamFlow applies the authenticated Dispatcharr user's `custom_properties.allowed_m3u_profile_ids` to provider probes. The value is read from `GET /api/accounts/users/me/` with the configured API key or username/password account. A missing or null value is unrestricted, an empty list allows no provider profiles, and a list of IDs allows only those active profiles. No additional StreamFlow setting is needed. Configure the allowlist in Dispatcharr: **System -> Users -> Edit user -> Permissions -> Allowed Provider Profiles**. Sign in as another administrator to edit the StreamFlow user; Dispatcharr hides the Permissions tab when editing your own account.

The full provider inventory remains available for viewer accounting. Only allowed profiles contribute checker capacity or appear as usable slots in the Stream Checker Profile Matrix. Viewers on another profile that shares the same credential route still consume its capacity; viewers on unrelated forbidden credentials do not consume allowed-profile capacity.

Parallel, sequential, one-off, bitrate recheck, loop and Shadow Monitor probes use the same permissions and reservation rules. Restricted users never fall back to the original provider URL when no allowed profile is usable. Missing or unreadable permissions skip a check with an explicit reason and do not produce a new dead-stream result. Existing dead-stream history is retained; use a deliberate recheck to reevaluate earlier failures.

Rights are cached in memory for at most 15 seconds and refreshed at the start of ordinary probe runs. Failed refreshes revoke check permission and are retried after a short backoff. Connection identity changes invalidate cached rights. A changed permission snapshot cannot commit a reservation resolved against older permissions; active probes use the existing preemption checks to stop when their reservation loses authority.
