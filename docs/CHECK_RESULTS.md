# Investigate a saved check

## Notifications on `dev`

Open the **bell** above the desktop navigation or in the mobile header. The
badge counts unread warnings, checks completed with warnings and failures.
Successful and stopped checks stay in history without increasing the count.
Opening the list keeps warnings unread. Follow a link,
choose **Mark as read** for one item or choose **Mark all as read**. Press
**Escape** to close the list. Marking a warning as read leaves the condition
and any active connection banner unchanged.

| Item | Where the link goes |
| --- | --- |
| Automation, batch or single-channel check | **View run** opens the saved result in **Changelog → Compare checks** |
| Rejected key, failed password login, missing administrator access or temporary delay | **Connection settings** opens **Settings → Connections** |
| Active channels skipped at the watcher limit | **Watcher limit** opens **Shadow Monitor → Configuration → Max concurrent watchers** |

The list includes up to 20 retained check reports, including failed and stopped
checks. The most recent warning of each kind stays in memory until restart.
Observations less than five minutes apart update the same warning. Its count
measures observations, not the number of viewers or skipped channels. Check
the current status before changing a setting. A saved access pause can appear
again after restart.

The list refreshes with connection status when the page is visible. It omits
network addresses, credentials, channel names and raw errors in both privacy
modes. Only read markers are stored in the browser. If local storage is
unavailable, those markers last until the page reloads.

## Small screens on `dev`

In **Stream Checker**, **Changelog**, **Analytics** and the lists under
**Settings → Automation**, narrow screens show cards in place of wide tables.
Look at the status and reason first. Select a detail heading such as **Run
details** or **Compare measurements** to expand it. With a keyboard, use
**Tab** to focus the heading, then **Enter** or **Space** to toggle it.
Expanding a card leaves the check and its settings untouched.

## Follow a result

1. Open **Dashboard → Latest saved check**. Choose a count to see the channel and stream pairs behind it. A stream assigned to two channels counts once in each channel. Image and sound problems can overlap.
2. Select a channel name to inspect its current assignments, saved measurements, matching rules and recorded events. Close the dialog to return to the same page. **Streams → Explain this ranking** shows the decision for the selected report.
3. Choose **Open these results in Changelog** to keep the run ID and category. Click a change count to narrow the results. Browser Back returns to the dashboard selection.

The same channel view is available from **Channels** and the **Changelog** comparison. Its seven most recent indexed checks can include single-channel and batch reports. An explicitly selected older retained report is included too.

The date beside a run ID is the report's run time. A timestamp beside an individual stream records when its primary probe finished, even if a later bitrate retry or a pause delayed the report. Cached or skipped rows and older reports may have no measurement timestamp.

## Compare runs

Open **Changelog → Compare checks**. StreamFlow looks for a previous completed Full Check covering comparable channels and periods. A single-channel or queue check can be filtered directly. Use a numeric run ID for a retained check outside the recent suggestions.

- New, ongoing and recovered problems use the channel ID and stream ID together. Gaps, missing tests and changes to the recorded profile can prevent a comparison. A source that disappears does not count as recovered.
- A change at the top and the loss of the last working source are channel events. Each matching channel is counted once per event.
- A report position on an older entry only describes the saved list. New checks can also record the selection made by the checker.
- The date-range view searches retained Full Checks. Raw report retention limits which days can still be inspected.

## Compare providers

Open **Analytics → Providers**. Select one or two accounts and choose a period. Account IDs bind the measurements. Names are current labels and can change. Select a day or open a run to see its contributing assignments. **Analytics → Channels** lets you search for a channel by name or ID.

The overview uses compact counters from new checks for up to 30 UTC days. Existing reports can be inspected separately while retained. Check the observed days, measured and skipped counts and the sample size for each detector. An untested detector has no rate. A measured zero is a valid result.

## Review recommendations

On `dev`, open **Analytics → Recommendations**. Review the observation window,
sample size and threshold on each card. A lack of usable evidence is shown
separately. Follow the link to inspect the setting, then decide whether to edit
and save it. **Refresh recommendations** only reads stored data.

The page uses seven UTC calendar days. It checks for recurring provider
failures, frequent blank video, long checks and overlapping schedules. Capacity
waits and channels without a working backup use the latest eligible Full Check.
These two checks need a readable report of at most 32 MiB. Overlapping waits
cannot be added together to predict time saved.

If other checks occupied the account slots, review **Settings → Automation →
Periods** for competing checks. A longer provider timeout cannot add capacity.
Viewer and shadow monitor waits do not count toward this threshold. The live
summary can include reused stream results. Use the measured and skipped
counts in the saved check to see how many probes actually ran.

New checks convert container-local times to UTC before storing the report and
its daily counters. Older reports without an offset can appear on a neighboring
day or enter the recent history late. Existing timestamps are left unchanged.

## Preview a profile

Open a profile and choose **Stream Checking → Preview scores and stream order**. Select up to 20 channels, edit the draft settings and choose **Compare scores**. The preview reuses saved measurements. It does not open streams, save settings or update assignments.

Check the source and time of the measurements. A historical replay holds the candidate set and actual test results fixed. A rule requiring an unrecorded probe can leave the result undecided. Current inventory data may combine different checks. It cannot reconstruct earlier viewer protection or the outcome of an exact tie. A saved result is shown separately if it cannot be reproduced.
