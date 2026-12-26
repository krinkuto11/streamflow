# System Health

Open **Settings → System Health**. Refresh reads local status, including service readiness, the data cache, migrations, storage, automation rules, optional integrations and the configured decoder. Some storage and policy checks are cached for up to 15 seconds. An unverified item is distinct from a failed check. Disabled optional integrations and CPU decoding are valid configurations.

**Run extended checks** uses the saved Dispatcharr connection to verify the current account and read the reported version. Version and account checks do not certify every API or test write permissions. A paused or cooling-down connection is respected. Resolve access errors in **Settings → Connections**. Teamarr status comes from the existing preflight worker and its last scan.

When the checker, scheduler work, monitoring sessions and proxy are idle, StreamFlow also runs a bounded SQLite quick check and generates two short H.264 and HEVC clips in temporary storage. These exercise FFprobe, CPU decoding, audio track selection, silence, black and frozen video detection, and the configured hardware path. No provider stream is opened. Skipped tests can be repeated after playback and active work have stopped. Only one diagnostic can run at a time. Wait at least 30 seconds between extended requests.

**Preview support report** shows the exact JSON to download. It contains diagnostic results and the time, component and severity of up to 25 recent warning or error events in memory. Raw log messages, URLs, credentials, channel names and account details are excluded. Review the report before sharing. Downloads are local and are never posted automatically.

## Network privacy

The sidebar reports StreamFlow’s own public exit address, which can differ from Dispatcharr’s. The server queries [Country](https://country.is/) for the requesting container’s IP and country, with [ipify](https://www.ipify.org/) as an IP-only fallback. Both requests originate from the server. No viewer or provider addresses are submitted. Results are cached for 15 minutes. A missing country leaves the address without a flag. Flags are bundled locally using [flag-icons](https://github.com/lipis/flag-icons). Network masking also hides the flag and tooltip.

## API

- `GET /api/system-health` returns the local report.
- `POST /api/system-health` with an empty JSON object runs the extended checks. It takes no URLs, commands, file paths or credentials.
- `409` indicates a diagnostic in progress. `429` indicates a cooldown or rate limit.
- Each check has an identifier, status and detail. Where applicable it also includes the next action and an internal settings link.
