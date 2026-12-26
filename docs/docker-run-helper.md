# Optional Docker run helper

This experimental helper lets a Full Check request a container restart and
poll Docker health. Profiles without Docker actions and profiles that use
only webhooks can run without it. Start in simulation mode. Keep existing
external automation in place during evaluation and never let two systems
execute the same restart.

## Permission boundary

Access to the Docker socket effectively grants control of the Docker host.
Even a read-only bind mount of the socket can carry write requests. Never mount
it in StreamFlow. The helper is a separate, trusted process. Its API restricts
what a client can request. A compromised helper with direct access to Docker
could still control the host. A separately managed, narrowly restricted socket
proxy can further limit this risk.

Give the helper its own network namespace outside any service it may restart.
Use a dedicated **internal Docker bridge** shared with just the StreamFlow
network namespace. The endpoint uses HTTP with a bearer secret. Keep it
private and leave the host port unpublished. Anyone with the token and access
to the bridge can request a restart of an allowed service. StreamFlow checks
playback and scheduling. The helper cannot independently verify viewers.

## Install

Build the separate image with context `docker/run-actions-helper`. It needs
only Python's standard library. The `PYTHON_IMAGE` build argument can point
to a reviewed Python image pinned by digest. Docker Engine must support the
v1.44 API. Keep Docker's default short-ID hostname and the helper image label
`org.streamflow.actions.helper=true` so it can reliably exclude itself.

Prepare two directories on the host.

- The read-only configuration directory contains `token` and `targets.json`.
  Use a unique random token with 32–4096 printable ASCII characters excluding
  spaces. A trailing newline is fine. Give UID 65532 read access and keep the
  directory private. Mount the directory so atomic file replacements are visible.
- The persistent receipt directory must be writable by UID 65532, mode 0700,
  and support local SQLite transactions and file locking. Do not share it
  with other processes or delete it on upgrade. Run one helper per directory.

An example `targets.json` maps a stable alias to the exact Docker name.

```json
{
  "media_route": "sample-media-service"
}
```

Add the Docker label `org.streamflow.actions.allow=media_route` to that
specific target. Existing containers may need recreation for a label change.
Every target must have its own unique alias and name. The helper checks
the name, label, running state and immutable container ID. Stopped, paused
or replaced containers cannot be started through this endpoint.

The following Compose fragment assumes a deployment from the repository root.
Set `HELPER_CONFIG` and `HELPER_RECEIPTS` to the prepared host directories.
Set `DOCKER_SOCKET_GID` to the numeric group permitted to use the socket.
Attach the existing StreamFlow service to the `actions` network in addition
to its current networks. If StreamFlow shares another service's network
namespace, attach that owner instead.

```yaml
services:
  streamflow-helper:
    build: ./docker/run-actions-helper
    restart: unless-stopped
    networks: [actions]
    user: "65532:65532"
    group_add:
      - "${DOCKER_SOCKET_GID:?Set the socket group}"
    read_only: true
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ${HELPER_CONFIG:?Set the configuration directory}:/etc/streamflow-helper:ro
      - ${HELPER_RECEIPTS:?Set the receipt directory}:/var/lib/streamflow-helper
networks:
  actions:
    internal: true
```

In StreamFlow's data directory, `run-actions.json` contains the helper's
base URL, the same private token and the Docker aliases available to profiles.
Replace the placeholder below with the actual token and keep that file private.

```json
{
  "mode": "simulation",
  "helper": {
    "url": "http://streamflow-helper:8787",
    "token": "<replace-with-a-private-random-token>"
  },
  "docker": ["media_route"]
}
```

Review simulated actions before using live mode. Disable duplicate external
restart jobs before setting `external_restarts_disabled` to true. Use a
separate health wait after restart when the next step requires a ready
service. Configure a Docker health check on the target first.

## HTTP and recovery

Send a JSON object to `POST /v1/action` on port 8787 with
`Content-Type: application/json` and `Authorization: Bearer <token>`.
Each request has exactly six fields.

| Field | Accepted value |
| --- | --- |
| `operation` | `restart`, `health` or `receipt` |
| `target` | Configured alias |
| `run_id` | `automation-<unix-seconds>-<sequence>` with numeric components |
| `phase` | `before` or `after` |
| `action_id` | Stable ID of the restart step when querying its receipt |
| `expires_at` | Integer Unix timestamp in seconds, in the future and at most 915 seconds ahead |

IDs and aliases must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`. Use a fresh
expiry for each poll and keep host clocks synchronized. Invalid requests,
credentials or configuration return non-2xx responses. A valid request
returns a JSON object with one `state` field. HTTP 200 confirms the transport
even if the operation failed.

- `restart` first commits a `pending` receipt. A worker rechecks target
  identity and expiry and issues one Docker restart with a ten-second stop
  timeout. Poll `receipt` for the same run, phase, action ID and target.
  `succeeded` confirms the restart or an observed fresh start of that same
  container within the dispatch window. It does not confirm service health.
- `receipt` returns `missing` if no request is recorded. `failed` means the
  operation was declined or failed. `unknown` means the outcome remains
  uncertain. Only inspect the receipt after ambiguous delivery. Do not
  automatically resubmit a restart or change its identity to force another.
- `health` performs a single inspection. Poll for `healthy`. Other responses
  include `starting`, `unhealthy`, `missing` for a missing container or
  health check, `unknown` for unavailable information and `failed` for denied access.

SQLite records are retained across restarts. A second action ID cannot restart
the same alias or container twice in one run and phase. A helper restart
never replays queued work. Recovery marks unsent reservations failed and
checks ambiguous outcomes against the original container ID and start time.
A missing receipt volume loses that protection. Stop automated restarts and
verify the current service state manually if it is lost.
