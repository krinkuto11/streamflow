# Full Check maintenance

A regular scheduled or manual Full Check can pause during its quality stage. Use Pause while measurements are active. A pause lets admitted work drain, releases checker ownership and keeps the original run ID. Wait for **Paused** before updating the container. Allow time for the current channel and any admitted probes to finish or release their slots. Stopping a run remains a cancellation.

While paused, scheduled ticks cannot start a second Full Check. Resume reloads the Dispatcharr inventory, checks assignments and profile settings, and skips playlist updates, validation and matching. It reuses confirmed results for up to 24 hours if channel identity, stream IDs, order, accounts and sources still match. Interrupted, changed and stale items need fresh work. Stream Checker and Dashboard show the overall total. **Since resume** counts only the current segment and lists the number processed before the break. Elapsed time counts each segment once and excludes the maintenance break. Previously saved reports are unchanged.

If a profile, priority or assignment changed, review the explanation and discard the saved run before deliberately starting a new one. An unavailable inventory or a running monitoring session may only require waiting. Discard advances the original periods like a manual stop. If the previous process was publishing the report, inspect Changelog before discarding. No report is retried automatically.

## Automatic recovery after a restart

**Settings → Advanced → Run Policy → Automation Run Policy → Auto-resume Full Checks after restart** is on by default. Turn it off and select **Save Changes** to review interrupted checks manually. The setting applies to both scheduled and manually started Full Checks.

StreamFlow can continue the same run if it was actively checking quality and saved progress within the last 24 hours. **Auto-resume pending** means StreamFlow is waiting for authenticated Dispatcharr access and a fresh inventory. If Dispatcharr rejected the credentials, update them under **Settings → Connections**. StreamFlow respects the access pause while it waits. It validates the saved run and reuses eligible results as it would for a manual resume.

Choose **Keep paused** on the startup screen or Dashboard to cancel automatic recovery for this run and keep the saved results. The Dashboard also offers **Resume now** and **Discard paused run** while recovery is pending. **Resume now** still requires a successful inventory check.

Deliberately paused checks stay paused. Stopped checks never restart automatically. Changing the Dispatcharr base URL requires manual review, even if the new server uses the same channel IDs. Checkpoints created by older versions without a recorded running state, stale checkpoints and interruptions outside the quality stage also require review.

The existing database stores one manifest and confirmed per-channel rows. They contain IDs, fingerprints and selected numeric or categorical measurements. Raw URLs, credentials, labels and arbitrary error text are excluded. Names for confirmed streams come from the refreshed inventory when present. Keep the existing data volume across container updates.

## API

Read `GET /api/automation/status` and use the exact `run_status.run_id` as `{"run_id":"..."}` in a POST to `/api/automation/pause-run`, `/api/automation/resume-run` or `/api/automation/discard-run`. A 202 response acknowledges the request. Refresh status to confirm the transition. A 409 means the observed state no longer permits the operation. Ordinary connectivity retries continue using their existing policy.

While `run_status.auto_resume_pending` is true the state remains `paused`. Sending `pause-run` at this point keeps the check paused for manual recovery. The global boolean `auto_resume_full_check` is available through GET and PUT on `/api/settings/automation/global`.

## Optional overlap

Open **Settings → Advanced → Run Policy → Automation Run Policy → Channel overlap (experimental)**. Choose a limit and select **Save Changes** before starting a Full Check.

| Setting | What to expect |
| --- | --- |
| 1 channel (off) | Default. Finish each channel before starting the next. Parallel work within a channel still follows the worker settings. |
| Up to 2 channels | The original opt-in behavior. A and B can share slots. Once A saves, B can share with C. |
| Up to 3 channels | A fast provider can move through B and C while A is still measuring. |
| Up to 4 channels | The same rule extends through D. After A saves, the window can advance to B through E. |

For example, one provider may have two logins and just one source on A. The other login can start B. If B has no sources from this provider, a window of three can reach C. With four channels and just one free login, B, C and D can use it in turn. A larger window helps only when spare capacity and eligible sources coincide.

Missing bitrate measurements are retried one at a time. If A needs two retries from one provider followed by two from another, the first provider can start a full measurement on B during the third retry. A provider with another retry pending on A keeps its place. StreamFlow checks viewer activity and capacity again before starting each measurement.

The window includes the current channel. All channels share the worker, provider and login limits. Playback, pending primary work and bitrate retries have priority. Each probe keeps its profile and measurement duration. The scheduler checks availability again before every start. An interrupted or declined probe can return to the ordinary check.

Adjacent channels must share the same automation profile. Monitoring sessions, unavailable or ambiguous routes, targeted checks and scheduled grace checks can restrict overlap. Local RTSP sources require verified finite capacity. Accounts sharing the same device address wait for their regular pass. Independent providers can still proceed.

**Stream Checker → Current Progress** and **Dashboard** show totals and active accounts per channel. A card marked **Queued** or **Awaiting validation** has no active measurement. The layout keeps the selected number of positions when a channel finishes. The next channel becomes primary. Dashed cards reserve space until fresh status arrives. The detailed table follows the primary channel and waits for matching data during a handoff. Scoring, updates and checkpoints stay in channel order.

Set **1 channel (off)** to disable overlap. Reducing the limit before resuming a paused run also reduces its remaining window. An increase takes effect on a fresh run. Previously enabled configurations and checkpoints without a saved limit use two channels.

### When a Teamarr event takes priority

If you select **Resume** while event checks still own the checker, the same Full Check waits for its turn. With the automation scheduler stopped, it returns to **Paused** after five minutes if the checker is still busy. You can try **Resume** again once the queue clears. **Stop Full Check** cancels the waiting resume and discards its checkpoint. The event queue stays independent.

The checker gives outstanding lookahead probes a shared 250 milliseconds to report before withdrawing them and releasing their slots. Viewer protection remains active throughout. The Full Check bar keeps its own channel count. **Current Progress** shows the event name and its stream details separately. The empty positions in the overlap grid belong to the Full Check. They fill again as regular channels start.

For example, if a source on channel C finished while A and B were active, StreamFlow can keep that result across an event check. It verifies the current assignment, source, route, profile and measurement settings before using it. A newer event measurement takes precedence. Interrupted probes may need a fresh check. Viewer protection and capacity limits still apply. These temporary results stay in memory within the current batch and do not replace saved pause checkpoints.
