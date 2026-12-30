# StreamFlow

[![Release](https://img.shields.io/github/v/release/krinkuto11/streamflow)](https://github.com/krinkuto11/streamflow/releases/latest) [![Tests (main)](https://img.shields.io/github/actions/workflow/status/krinkuto11/streamflow/tests.yml?branch=main&event=push&label=Tests%20%28main%29)](https://github.com/krinkuto11/streamflow/actions/workflows/tests.yml?query=branch%3Amain) [![Docker build (dev)](https://img.shields.io/github/actions/workflow/status/krinkuto11/streamflow/ci.yml?branch=dev&event=push&label=Docker%20build%20%28dev%29)](https://github.com/krinkuto11/streamflow/actions/workflows/ci.yml?query=branch%3Adev) [![License](https://img.shields.io/github/license/krinkuto11/streamflow)](LICENSE) ![AI assisted](https://img.shields.io/badge/AI-assisted-8b5cf6)

Automated IPTV stream management for Dispatcharr. StreamFlow refreshes playlists,
matches streams to channels, checks measured stream quality and writes the chosen
stream order back to Dispatcharr. Run the steps manually or schedule them with
profiles for individual channels and groups.

<img src="docs/screenshots/readme-dashboard-dark.png" alt="StreamFlow dashboard showing a completed run, channel counters, schedules and playback status with example data" width="960">

## Features

- **Profiles and schedules:** independently control playlist refresh, stream matching and quality checks; assign interval, cron or EPG-based schedules.
- **Stream matching:** regex and TVG-ID matching, provider filters and priorities, previews, validation and bulk pattern assignment.
- **Quality checks** use FFmpeg/ffprobe to measure bitrate, resolution, frame rate, codec and HDR. Profiles control scoring, reordering and optional checks for black or frozen video and silent audio.
- **Capacity and recovery:** provider/profile stream limits, active-viewer protection, queue progress, dead-stream tracking, quarantine and revival.
- **Teamarr Event Preflight:** optional checks of streams already assigned to Teamarr-managed event channels, with configurable checks before and after an event starts. Teamarr remains responsible for event matching.
- **Stream Monitoring:** monitoring sessions with source health, reliability, screenshots, speed history and a timeline. Supported AceStream sources can use optional OpenStream API monitoring.
- **Shadow Monitor:** optional viewer-side monitoring and recovery for active channels, with its own watcher identity and channel scope.
- **Playback stability history:** optionally record delivery stalls and source switches from existing Dispatcharr viewer sessions without opening another provider connection; persist history and opt selected profiles into stability-based score deductions.
- **Dashboard and analytics:** run stages, a shared live progress bar, saved stream results by run, schedules, playback status and historical charts.
- **Appearance and Help:** responsive desktop/mobile navigation, Light/Dark/Auto/Matrix appearance, and in-app operator guides with setting locations.
- **Hardware and API:** CPU probing by default, optional supported hardware acceleration with CPU fallback, and a REST API.

<details>
<summary>Preview monitoring in Matrix appearance</summary>

<img src="docs/screenshots/readme-monitoring-matrix.png" alt="StreamFlow monitoring detail in Matrix appearance showing stable, review and quarantined sources with example data" width="960" loading="lazy">

</details>

Screenshots use example data. See the [latest stable release](https://github.com/krinkuto11/streamflow/releases/latest),
the [2.11.0 upgrade notes](docs/release-2.11.0.md) and the [changelog](CHANGELOG.md).

## Requirements

- A running Dispatcharr instance reachable from the StreamFlow container, with an administrator API key or administrator account (user level 10 or higher).
- Docker and Docker Compose for the installation below.
- Optional: Teamarr for event preflight, or an OpenStream server for OpenStream monitoring sessions.

Dispatcharr is available in Unraid Community Applications.

## Install StreamFlow

The supplied Compose file uses the stable image and exposes StreamFlow on port
`5000`. Before starting, review the host port and the persistent data path in
[`docker-compose.yml`](docker-compose.yml). The host directory mounted at
`/app/data` must be writable and holds the database, settings and history.

```bash
git clone https://github.com/krinkuto11/streamflow.git
cd streamflow
touch .env
# Review ports and the /app/data volume in docker-compose.yml.
docker compose up -d
```

The Compose file requires `.env`; an empty file is enough when configuring the
Dispatcharr connection through the UI. Open **http://localhost:5000**, or use the
Docker host's address and your configured port when connecting remotely.

| Image | Purpose |
| --- | --- |
| `ghcr.io/krinkuto11/streamflow:latest` | Current stable release |
| `ghcr.io/krinkuto11/streamflow:2.10.0` | A specific stable release |
| `ghcr.io/krinkuto11/streamflow:dev` | Development builds; review changes before updating |

To update the image selected in your Compose file:

```bash
docker compose pull
docker compose up -d
```

Keep a backup of the persistent data directory before updating.

### Unraid

An [Unraid DockerMan template](templates/streamflow.xml) is provided with a
persistent Appdata path, an editable host port and Unraid user/group defaults.
See the [Unraid installation guide](docs/unraid.md), including
[optional GPU acceleration](docs/unraid.md#optional-gpu-acceleration).
Community Applications listing is pending submission and review.

## First setup

1. Complete StreamFlow's setup wizard with a Dispatcharr **Base URL** and **API Key**, or **User / Pass**. Use an address reachable from the container; `localhost` inside it refers to StreamFlow itself. Later connection changes are under **Settings → Connections → Dispatcharr Connection**.
2. Configure the steps you need under **Settings → Automation → Profiles**. Add schedules under **Settings → Automation → Periods** and assign them to channels or groups from **Channels**.
3. Configure matching patterns if needed, then start a check manually and inspect its results before enabling scheduled removal or other destructive profile actions.
4. Enable optional integrations only when needed. OpenStream credentials are under **Settings → Connections → OpenStream**; Teamarr is configured on **Teamarr Preflight**.

Playback stability recording and its use in profile scoring both default to
**off**. Collection is under **Settings → Monitoring → Playback Stability →
Record Playback Stability**. To use collected evidence, edit a profile under
**Settings → Automation → Profiles → Edit profile → Stream Checking → Stream Quality Scoring → Use Playback
Stability**. Sources without enough history retain their existing quality score.

For setup, capacity, hardware and troubleshooting details, use the in-app
**Help** page or the [operations guide](docs/operations-guide.md).

## Investigate a check on `dev`

These steps describe the development branch. The stable image may have different controls.

1. Open **Dashboard → Latest saved check** and select a count. Choose **Open these results in Changelog** to keep the run and result category. **Changelog → Compare checks** shows new, ongoing and recovered problems against the previous comparable Full Check.
2. Select a channel name in **Channels**, the dashboard results or the comparison. Review current assignments, saved measurements, matching rules and logs. Open **Streams → Explain this ranking** to inspect a saved decision.
3. Use **Analytics → Providers** to compare two accounts by ID over 7 or 30 days. Check sample sizes, skipped checks, waits, retries and audio or video issues. The 30-day counters build up from new checks after the update. Raw reports are kept for seven days. **Analytics → Channels** lets you search by name or ID.
4. To try a scoring change offline, edit a profile under **Settings → Automation → Profiles**. Open **Stream Checking → Preview scores and stream order**, select up to 20 channels and choose **Compare scores**. The preview uses saved measurements without opening streams, saving the draft or changing Dispatcharr assignments.

For eligible Full Checks, the **Dashboard** offers **Pause** and **Resume**.
After a StreamFlow restart, an interrupted quality check continues automatically
once StreamFlow refreshes the Dispatcharr inventory and validates the saved run.
Choose **Keep paused** during startup to resume it manually later. A manual pause
survives restarts. Stopping a check cancels pending work and cannot be undone.
To turn off automatic recovery, open **Settings → Advanced → Run Policy →
Automation Run Policy → Auto-resume Full Checks after restart** and save.
Use the search in
**Settings** to find a profile or open **System Health** to preview a support report.

On `dev`, **Settings → Advanced → Run Policy → Automation Run Policy → Channel overlap (experimental)**
sets how many adjacent channels a Full Check can work on. The default is
**1 channel (off)**. Existing users who opted in keep a limit of two.
Choose up to three or four to let a free provider slot move from B to C and
D while A is still measuring. During serial bitrate rechecks, a provider
can start work on later channels as soon as its last pending recheck
finishes. All channels share the existing worker,
provider and login limits. Playback takes priority. Open **Stream Checker
→ Current Progress** to see which channels and accounts are measuring.
Cards stay in place between channels. Dashed positions have no confirmed
measurement details to show yet.
See [Full Check maintenance](docs/full-check-maintenance.md) for examples,
pause and resume behavior.

When a queued **Teamarr Preflight** runs between Full Check channels, the
progress bar keeps the Full Check total. **Current Progress** identifies
the event separately and keeps the channel positions visible. Completed
measurements from later channels are checked again for eligibility before
reuse. See [Teamarr stream details](docs/teamarr-preflight-stream-details.md)
for queue status and history.

## Notifications and mobile views on `dev`

Select the **bell** in the sidebar or the phone header to see recent checks,
Dispatcharr connection warnings and channels skipped at the Shadow Monitor
limit. Only unread warnings and failures increase the badge count. Successful
and stopped checks stay in the list. **View run** opens the saved check. Warning links take you to the
relevant setting. **Mark all as read** applies to this browser.

On narrow screens, **Stream Checker**, **Changelog**, **Analytics**, automation
profiles and schedules show cards. Expand a card to inspect measurements or
limits. The [check results guide](docs/CHECK_RESULTS.md#notifications-on-dev)
explains what the bell retains and how to use the cards with a keyboard.

## Tune checks on `dev`

In **Settings**, the **profile editor** and **Stream Checker**, choose **Basic**
for common settings and guidance or **Advanced** for all controls. The view is
saved in this browser. Switching views keeps your draft and any active rules.
Search results can temporarily show hidden settings.

- **Analytics → Recommendations** explains what was measured, what to investigate and where to make a change. Capacity waits distinguish slots used by other checks, external provider usage and the global worker limit. Opening a suggestion never applies it.
- In **Settings → Automation → Profiles → Edit profile → Stream Checking**, choose **Advanced**. **Adaptive check intervals** can reuse healthy backup measurements on scheduled Full Checks. A manual Full Check bypasses adaptive intervals.
- In the same step, open **Preview scores and stream order** and choose **Preview reliability** to compare the same draft with and without a reliability deduction. Review the evidence before enabling **Stream reliability** and saving the profile.

Both rules start **off**. Existing schedules and ranking rules stay in effect.
See [profile options](docs/automation.md#optional-check-policies-on-dev) and
[how to read recommendations](docs/CHECK_RESULTS.md#review-recommendations).

## Documentation

| Guide | Contents |
| --- | --- |
| [Check results](docs/CHECK_RESULTS.md) | Saved runs, channel details, provider comparisons and offline score previews on `dev` |
| [System Health](docs/system-health.md) | Diagnostics, support report preview and download, and public IP privacy |
| [Operations](docs/operations-guide.md) | Setup, authentication, capacity, hardware, Shadow Monitor, Teamarr Preflight and troubleshooting |
| [Automation](docs/automation.md) | Profiles, periods, channel/group assignments and EPG schedules |
| [Run Actions](docs/run-actions.md) | Experimental profile actions before and after Full Checks on `dev`, including simulation |
| [Stream matching](docs/stream-matching.md) | Regex, TVG-ID, provider priorities, bulk assignment and validation |
| [Regex transfers](docs/regex-transfers.md) | Export channel rules and review changes before importing |
| [Stream checking](docs/stream-checking.md) | Measurements, scoring, dead streams and concurrency limits |
| [Stream monitoring](docs/stream-monitoring.md) | Sessions, source reliability, timelines, screenshots and OpenStream |
| [Playback stability](docs/dev-playback-stability-changelog-20261007.md) | Optional passive history, scoring, settings and measurement limits |
| [Matrix appearance](docs/matrix-theme.md) | Palette, appearance selection and validation |
| [REST API](docs/API.md) | API reference |
| [Development](DEVELOPMENT.md) | Local development and tests |
| [Dependency management](docs/dependency-management.md) | Dependabot policy, review checks and lockfile maintenance |
| [Unraid](docs/unraid.md) | DockerMan installation, persistent storage, updates, GPU acceleration and Community Applications submission |
| [Changelog](CHANGELOG.md) | Release changes |

## License

[Apache License 2.0](LICENSE).
