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
