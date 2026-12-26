# Full Check maintenance

A regular scheduled or manual Full Check can pause during its quality stage. Use Pause while measurements are active. A pause lets admitted work drain, releases checker ownership and keeps the original run ID. Wait for **Paused** before updating the container. A pause can take as long as the current channel or pair. Stopping a run remains a cancellation.

While paused, scheduled ticks cannot start a second Full Check. Resume reloads the Dispatcharr inventory, checks assignments and profile settings, and skips playlist updates, validation and matching. It reuses confirmed results for up to 24 hours if channel identity, stream IDs, order, accounts and sources still match. Interrupted, changed and stale items need fresh work. The queue counts remaining work. Automation progress includes previously confirmed channels. Elapsed time excludes the maintenance break.

If a profile, priority or assignment changed, review the explanation and discard the saved run before deliberately starting a new one. An unavailable inventory or a running monitoring session may only require waiting. Discard advances the original periods like a manual stop. A leftover checkpoint after an unexpected restart requires a decision as well. If the previous process was publishing the report, inspect Changelog before discarding. No report is retried automatically.

The existing database stores one manifest and confirmed per-channel rows. They contain IDs, fingerprints and selected numeric or categorical measurements. Raw URLs, credentials, labels and arbitrary error text are excluded. Names for confirmed streams come from the refreshed inventory when present. Keep the existing data volume across container updates.

## API

Read `GET /api/automation/status` and use the exact `run_status.run_id` as `{"run_id":"..."}` in a POST to `/api/automation/pause-run`, `/api/automation/resume-run` or `/api/automation/discard-run`. A 202 response acknowledges the request. Refresh status to confirm the transition. A 409 means the observed state no longer permits the operation. Ordinary connectivity retries continue using their existing policy.

## Optional overlap

Open **Settings → Run Policy → Channel overlap (experimental)**. The default processes one channel at a time. With overlap enabled, only eligible independent adjacent channels may share spare measurement capacity. The existing stream scheduler still controls reservations, global limits and playback priority. Measurements use the configured duration. Changes are applied per channel. If eligibility cannot be established, work stays serial. Turn the option off before the next Full Check to return to the previous behavior.
