# Stream Checker module boundaries

`apps.stream.stream_checker_service.StreamCheckerService` remains the public
entry point and singleton owner. It initializes configuration, queue, progress,
trackers, synchronization primitives, lifecycle threads, and operation state.
The worker/scheduler and dispatch methods remain in this facade.

Stateless behavior mixins in `apps.stream.checker` operate on that same service
instance. They do not construct additional queues, locks, progress stores,
provider limiters, or trackers, and do not start independent lifecycle threads.
Calls between responsibilities use the existing service methods and retain
queue-entry tokens, batch/progress generations, and lock ordering.

| Module | Responsibility |
|---|---|
| `queue.py` | Admission, specialized gates, draining, clear and abort |
| `ownership.py` | Operation reservations and authorized terminal/side-effect transitions |
| `inventory.py` | Fresh assignments, provider inventory, capacity and viewer protection |
| `classification.py` | Thresholds, quality classification, scoring and sort keys |
| `bitrate.py` | Current-measurement evidence and deferred bitrate rechecks |
| `connectivity.py` | Fail-closed connectivity checks and bounded recovery |
| `changelog.py` | Generation-owned batch result aggregation |
| `status.py` | Status snapshots, stale diagnostics and queue estimates |
| `snapshots.py` | Run evidence and visibility result reporting |
| `batch.py` | Synchronous multi-channel execution and result counts |
| `batch_forecast.py` | Remaining work, observed pace and live capacity reasons |
| `channel_overlap.py` | Admission and measurement handoff for a pair of adjacent channels |
| `spare_rechecks.py` | Share reservations with serial bitrate retries while keeping next-channel probes on their full measurement plan |
| `spare_capacity.py`, `../spare_probes.py` | Validate account routes and admit one wave of work on released slots |
| `channel_window.py` | Extend ordered handoff to three or four channels sharing one worker budget |
| `overlap_progress.py` | Track each admitted channel and detect simultaneous analyzer calls |
| `probe_handoff.py` | Carry active probes into the next channel under the same reservation and worker budget |
| `single_channel.py` | Direct channel refresh/matching/check orchestration |
| `single_stream.py` | Direct capacity-limited stream checks |
| `concurrent_channel.py` | Parallel channel orchestration |
| `channel_selection.py` | Profile precedence, explicit removal policy and source partitioning |
| `probe_batch.py` | Per-channel callback state and initial and serial probe dispatch |
| `channel_assignment.py` | Evaluate cached candidates and plan the ordered stream IDs |
| `stream_reports.py` | Shared current probe fields and direct and batch outcome rows |
| `provider_reports.py` | Account for late viewer skips and measured sources omitted by rank limits |
| `concurrent_progress.py` | Profile reservations, atomic live-row snapshots and initial probe callbacks |
| `bitrate_progress.py` | Serial bitrate recheck callbacks and terminal live-row updates |
| `heartbeat.py` | Periodic publication of current run snapshots |
| `sequential_channel.py` | Sequential channel orchestration |
| `loop_probes.py` | Capacity-limited loop analysis |
| `refresh_scope.py` | Playlist scope selection and refresh observation |

The existing `queue_execution.py` and `stream_stats_writer.py` behaviors remain
part of the composition. Probe result fields remain in `quality_report_fields.py`.

Callback factories receive the existing run values, mutable counters, status
mapping and synchronization objects explicitly. They return callable bundles;
they do not copy the run state or create locks. Heartbeat thread creation,
shutdown and joining remain in the channel orchestrator. The initial callbacks,
heartbeat and bitrate callbacks share the same revision/publication boundaries.

The channel orchestrator owns generation checks, abort handling and the sole
guarded write. Its result exposes `planned_streams_count` before viewer and
grace exclusions, scoped to explicit target IDs when supplied. The optional
`retained_streams_count` comes from the existing Dispatcharr readback or a
confirmed unchanged assignment. It includes protected and preserved custom
sources and reflects final filtering, including any revalidation on retry.
The `planned_skipped_count` covers grace reuse, protected viewers and late
deferrals among the planned sources. Legacy skip rows may also include
non-target sources kept for ranking. An early capacity rejection skips all
planned sources without confirming a new assignment.

`peak_probe_slots` measures simultaneous admitted initial probe calls within
one channel batch. Each attempt after viewer preemption counts while active.
Waiting workers, serial bitrate follow-ups, later loop probes and other
channels are excluded. Zero means no initial probe started. A maximum across
channels describes the busiest single batch, not global concurrency.

Connector/media bindings stay at the facade boundary. Properties return the
original callable rather than wrapping it, preserving its identity, attributes,
and replaceable integration/test bindings. Version-file discovery also stays
in the facade so its relative paths remain unchanged.

Validation includes source-AST comparison of the relocated methods (normalizing
only dependency access), followed by runtime regression and integration checks.
The source-location regression reads the actual concurrent/sequential methods
rather than assuming all execution code lives in the facade file.

## Parallel Teamarr preflight

Teamarr's `max_concurrent_checks` is a game-job limit, independent of
`concurrent_streams.global_limit`, which limits actual media probes. The default
of 1 retains serial execution. Values above 1 route preflights through the
existing priority queue; the worker dispatches bounded jobs from that queue.
Each completed job makes room for the next eligible entry in priority and
arrival order across all queue sources. A Teamarr game can fill that slot
without waiting for other games' long loop phases. If ordinary work is next,
no further games are admitted: active games finish and release their ownership,
then the ordinary worker handles that entry. Running games are not interrupted.
Ordinary checks and full automation remain exclusive and keep their existing
queue gates. Admission checks ordering and activates a matching entry under the
same queue lock; an ordinary entry is left queued with its original token.

`checker/parallel_preflight.py` owns dispatch. `checker/preflight_run.py` is an
execution-only context: it reuses the queue, provider limiter, trackers and
connectors, but owns in-memory progress, cancellation, and transient run state.
It starts no independent scheduler or worker service. Queue activation tokens
remain reserved until the entire job unwinds, including after clear/abort.
External aborts cancel all jobs; a run-local failure cannot cancel its siblings.

Initial probes, bitrate rechecks and loop tests all use one shared semaphore
for the active preflight group. Provider/profile reservations and viewer
preemption continue to use the existing account limiter. This does not bypass
or multiply account limits. Loop candidate eligibility, sampling duration,
penalties, ranking and playback behavior are unchanged.

The account limit in the scheduler log is the aggregate across independent
logins. Each login still has its own limit. A Dispatcharr proxy connection
uses one upstream slot even when several viewers share it. The scheduler
prefers a compatible login with no active streams. If those logins are busy,
it can check a different source using spare capacity on a login with viewers.
It skips a source already playing on the same login, including across channels,
and yields if a viewer starts watching that source during a probe. These
checks apply to forced Teamarr Preflight runs as well.

Status includes `parallel_checks`, with independent progress for every active
game. The Stream Checker page lets operators select the game to inspect.
The existing `progress` field remains available for older consumers.

## Full Check measurement and estimates

**Settings → Advanced → Run Policy → Automation Run Policy → Channel overlap (experimental)**
defaults to **1 channel (off)**. The settings API stores
`allow_channel_overlap` and an integer `channel_overlap_limit` from 2 to 4.
A disabled switch yields an effective limit of 1. Old enabled settings and
checkpoints default to 2. A resumed run takes the lower of the saved
and configured limits. The existing worker limit and measurement durations
apply at every window size.

All admitted channels need the same automation profile, fresh assignments
and distinct sources. At two, independent channels with verified default
routes can share a complete round. Shared providers may lend spare logins.
At three or four, verified sources from later channels are offered in order
per provider. Only a genuinely spare slot can advance. The current channel
keeps capacity for pending work, including retries. All remaining primary
work on a provider must already hold its reservations before it can lend
another slot. Providers absent from earlier channels are eligible too.
A local RTSP address shared by multiple accounts is ineligible for early
work. Tuning parameters do not identify separate pools of connections.
Unrelated verified providers can still proceed.

With four channels, B, C and D may measure while A is running.
After A commits, B can admit E while C and D finish. Each channel owns its
own probes and results. A shared semaphore enforces the worker limit across
transfers. All members share the lock for provider inventory refreshes. Outstanding
priority queue entries interrupt this chain. Bitrate retries run one at a
time. Each retry offers eligible streams to free providers again. An account
stays reserved until its last pending retry finishes, even when retries for
other accounts fall in between. A two-channel pair still lends each login
at most once. Wider windows can refill a released slot with the next
eligible stream. A preempted probe waits for regular admission.
Playback is checked again on
handoff and before scoring. Declined or preempted sources remain eligible
for the normal pass. A changed provider policy discards early results.

Monitoring sessions, active playback, targeted checks and scheduled grace
checks can prevent sharing. Loop checks, scoring, assignment writes and
checkpoints stay in channel order. A pause stops further admissions and releases reserved slots. Changed source or assignment snapshots invalidate early results.
The assignment writer checks the expected order again just before updating
Dispatcharr. External edits between this read and the write can still race it.

On resume, the checker compares provider IDs from either `m3u_account_id`
or `m3u_account`, including a nested `id`. A changed, missing or conflicting
provider ID requires a fresh check for that channel. An explicitly custom
source can have no provider.

The `queue` section of `GET /api/stream-checker/status` exposes the following.

| Field | Meaning |
|---|---|
| `eta_seconds`, `eta_window` | Remaining seconds and a heuristic range with `min_seconds`, `max_seconds` and `confidence`. The range is null for idle or unknown work. |
| `wait_reasons` | Live capacity deferrals grouped into `provider_capacity`, `viewers` and `global_limit`. An empty list means no confirmed reason. |
| `channel_overlap_enabled`, `channel_overlap_limit`, `active_channel_count` | Whether overlap is allowed, its effective limit and how many channels are currently in progress. |
| `channel_overlap_primary_id` | Primary channel ID during an overlapping batch, or null between channels and outside that mode. Match this against the separate progress response before rendering details. |
| `active_channels` | During a shared round or handoff, primary followed by up to three channels, with ID, display name, phase, totals, pending, running, waiting, finished, skipped, wait reasons and active accounts. Otherwise empty. |
| `total_streams_count`, `processed_streams_count` | Assignments at synchronous batch start and the share in finished channels, including skips. A resumed batch counts only the remaining channels. |
| `analyzed_streams_count` | Initial measurements reported by finished channels, including sources later filtered by ranking. Excludes cache hits, skips and repeat attempts. |

In saved Full Check reports, `check_timings.counts` can include
`overlap_admissions` (shared rounds admitted), `overlap_pairs` (rounds where
the primary and at least one following channel measured simultaneously)
and `overlap_streams` (measurements reused by each receiving channel).
Each round contributes at most one to each of the first two counts.
Each receiving channel records the results carried over. Its other probes may begin while those
measurements finish, under the same provider and global limits.

The initial estimate uses the existing duration and timeout calculation.
Completed channels inform an exponentially smoothed pace grouped by profile,
stream count and targeted scope. A different workload uses the current pace
per worker round. The checker retains up to 128 timing groups in memory for
24 hours, separated by analysis settings, concurrency, run mode, force and
overlap. A restart clears that history. Confidence stays low during capacity
waits or while any remaining group has fewer than three observations in this
batch. High confidence requires at least eight current observations per
remaining group and relative deviation below 15% for each. The range is a
heuristic and carries no statistical coverage guarantee.

### Reproducible simulation

`backend/tests/test_full_check_overlap.py` runs the real scheduler and a
synthetic analyzer. Its virtual clock repeats four channel durations of
30, 30, 60 and 90 seconds four times. Only the first two channels of each
group share the same profile. The simulated serial duration is 840 seconds,
compared with 720 seconds with overlap (14.3% shorter). Separate tests
compare rankings, measurement settings, reservations and writes.

| Serial progress | Actual remaining | Previous estimate | Smoothed estimate |
|---|---:|---:|---:|
| 25% | 630 s | 1440 s | 630 s |
| 50% | 420 s | 960 s | 420 s |
| 75% | 210 s | 480 s | 210 s |

The identical repetitions explain the exact estimates. A second replay
keeps the same profile order but varies channel times from 28 to 121 seconds.
Simulated duration falls from 927 to 809 seconds (12.7% shorter). All six
remaining times fall within the displayed ranges. The following table shows
absolute errors in seconds for the irregular replay at each checkpoint.

| Progress | Serial previous | Serial smoothed | Overlap previous | Overlap smoothed |
|---|---:|---:|---:|---:|
| 25% | 721 | 95 | 809 | 97 |
| 50% | 449 | 95 | 506 | 99 |
| 75% | 222 | 35 | 250 | 37 |

Both simulations exclude network, metadata, stagger and write delays. Real
savings depend on available slots, account separation, viewers and the
workload mix.
