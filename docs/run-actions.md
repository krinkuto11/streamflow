# Full Check actions on dev

Open **Settings → Automation → Profiles**, edit a profile and open **Run Actions**. The fifth card shows the enabled steps before and after the run. Both lists start empty. Saving an ordinary profile requires no action service. Configure actions on a test profile first.

Choose an action, set its trigger to manual, scheduled or both, and decide whether it is required. Move rows using the drag handle or the keyboard. Delete a row to remove it from this profile. Reuse an existing action to share its identity with another profile. Two independently added webhooks to the same alias have different IDs and will both run.

StreamFlow uses the profiles selected by the effective period assignments. It combines each list in dependency order. A shared ID runs once per phase. Identical restarts of the same target collapse to one step. Inconsistent options or cyclic ordering stop the plan before any steps run. Give each physical restart target one alias and one owner. Empty schedule ticks, individual checks, queue work and connectivity retries do not launch a new action sequence.

## Administrator configuration

The operator creates `run-actions.json` in the mounted StreamFlow data directory, normally `/app/data`. Use a private file readable by the StreamFlow service account. The profile stores aliases and options. URLs and bearer tokens stay in the mounted file. Only configure endpoints trusted to receive run IDs. Use HTTPS for remote systems and keep internal HTTP endpoints on isolated networks.

```json
{
  "mode": "simulation",
  "external_restarts_disabled": false,
  "connections": {
    "service": { "url": "https://service.example/ready" }
  },
  "webhooks": {
    "notify": { "url": "https://service.example/hook", "token": "replace-me" }
  }
}
```

- Without this file the catalog is disabled. A configured profile referencing an unavailable target cannot start until it is corrected. Profiles without actions remain unaffected.
- Simulation validates and records the sequence without sending calls, checking readiness or restarting containers. The Full Check itself still runs normally. Review the history under **Run Actions**.
- For real calls set `mode` to `live`. Before using restart or webhook steps, disable any duplicate external restart trigger and set `external_restarts_disabled` to `true`. This is an operator acknowledgment. StreamFlow cannot inspect host scripts. Keep unrelated watchdog functions enabled.
- Webhooks work without Docker. For Docker steps, see [Optional Docker run helper](docker-run-helper.md). Add `"docker": ["service"]` and `"helper": {"url":"http://streamflow-helper:8787","token":"replace-with-the-same-private-token-as-the-helper"}` to the file. StreamFlow itself never needs the Docker socket. Health checks require a configured Docker health check.

## Outcomes and recovery

Before Run waits for required prerequisites before playlist refresh and matching. Use **Wait for idle playback** before maintenance. StreamFlow also checks for playback and other work before every restart and webhook. Unknown playback status blocks those operations. A timeout skips the operation. Failed required steps halt the sequence. A blocked prerequisite does not mark sources dead. Review the pending run before resuming or discarding it.

**Check connection** waits for an HTTP success response. **Check Dispatcharr API** verifies API access. **Send Webhook** sends one JSON POST containing `run_id`, `phase` and `action_id`. An HTTP success response acknowledges delivery. Add a subsequent health or connection check if downstream work must finish before measurements. An uncertain delivery will not be retried automatically.

On resume StreamFlow checks for configuration changes, repeats readiness checks and skips acknowledged effects. A required Before Run step marked **Deferred before sending** can proceed on manual resume when playback and other work are idle. StreamFlow asks the Docker helper for a receipt if a restart was interrupted. If a webhook outcome is unknown, check the receiver before starting another run. A crash during playlist changes or report publication requires review before discarding the saved run.

After Run follows successful publication of the whole cycle. There is no completion action on pause, cancellation, failure or degraded completion. After Run failures are recorded separately and do not repeat or invalidate the saved measurements. The last 20 action plans retain step states and their contributing profile IDs. A recorded action is not a guarantee of application readiness.

An empty result does not trigger After Run. With the changelog disabled, a run with After Run steps stores only its latest completion receipt (run ID, outcome and counts) alongside the schedule. An unconfirmed save blocks further actions. Review the saved results before discarding an interrupted publication.
