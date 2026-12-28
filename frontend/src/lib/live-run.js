import { formatDuration } from './time-format.js'
import { getQueueEtaDisplay } from './queue-eta-display.js'
import { loadStreamCheckerPoll } from './stream-checker-poll.js'

const reasons = {
  viewers: 'Viewer playback is using capacity',
  provider_capacity: 'Waiting for a provider slot',
  global_limit: 'Global worker limit reached',
}

const count = value => Number.isFinite(value) && value >= 0 ? value : null
const waitText = values => Array.isArray(values)
  ? values.filter(key => typeof key === 'string' && Object.hasOwn(reasons, key)).map(key => reasons[key]).join(' · ')
  : ''
const validId = id => Number.isSafeInteger(id) && id > 0
const validCount = n => Number.isSafeInteger(n) && n >= 0
const counters = ['running', 'waiting', 'pending', 'finished', 'skipped']

// The first row owns the detail grid. Keep the order from this snapshot,
// independent of the cumulative queue totals.
// Never infer simultaneous checks from queue size, worker limits or the setting.
function activeChannels(rows, limit, primaryId) {
  if (!Array.isArray(rows)) return null
  if (!rows.length) return []
  // During a handoff the last confirmed row can stand alone. Older
  // responses without an explicit primary still require a complete pair.
  if (primaryId !== undefined && (!validId(primaryId) || primaryId !== rows[0]?.channel_id)) return []
  if ((rows.length === 1 && primaryId === undefined) || rows.length > limit || !rows.every(row => validId(row?.channel_id) && validCount(row.total) &&
      counters.every(key => validCount(row[key])) && counters.reduce((total, key) => total + row[key], 0) === row.total) ||
      new Set(rows.map(row => row.channel_id)).size !== rows.length) return null
  return rows.map(row => {
    const accounts = Array.isArray(row.accounts) ? row.accounts.filter(account =>
      validCount(account?.running) && account.running > 0) : []
    return {
      ...row,
      channel_name: typeof row.channel_name === 'string' ? row.channel_name.trim() : '',
      wait: waitText(row.wait_reasons),
      accounts: accounts.reduce((total, account) => total + account.running, 0) === row.running
        ? accounts.map(account => ({
          account_id: validId(account.account_id) ? account.account_id : null,
          name: typeof account.name === 'string' ? account.name.trim() : '',
          running: account.running,
        })) : [],
    }
  })
}

const clock = timestamp => new Date(timestamp).toLocaleString(undefined, {
  weekday: 'short', hour: '2-digit', minute: '2-digit',
})

export function queueTiming(queue, now) {
  const window = queue?.eta_window
  const min = count(window?.min_seconds)
  const max = count(window?.max_seconds)
  if (min !== null && max !== null && max >= min && max > 0) {
    return {
      remaining: formatDuration(min) + '–' + formatDuration(max) + ' remaining',
      end: clock(now + min * 1000) + ' – ' + clock(now + max * 1000),
      confidence: window.confidence,
    }
  }
  const estimate = getQueueEtaDisplay(queue)
  return {
    remaining: estimate.label || 'ETA unknown',
    end: count(queue?.eta_seconds) > 0 ? clock(now + queue.eta_seconds * 1000) : null,
  }
}

export function liveRun(automation, checker, now, stale = false) {
  const run = automation?.run_status || {}
  const queue = checker?.queue || {}
  const progress = checker?.progress || {}
  const paused = run.state === 'paused' || Boolean(run.can_discard && !run.active)
  const autoResumePending = paused && run.auto_resume_pending === true
  const full = paused || run.active || ['running', 'queued'].includes(run.state)
  // An inline preflight owns the detail pane, but the synchronous queue and
  // automation counters still describe the Full Check. Require live ownership
  // so an old preflight snapshot cannot turn a standalone check into a batch.
  const preflight = run.state === 'running' && run.stage === 'quality_checking' && !paused &&
    checker?.sync_batch_execution_active === true && !checker.parallel_checks?.length &&
    !stale && !checker.progress_stale && !progress.stale && progress.run_mode === 'teamarr_preflight' &&
    progress.is_single_channel_check === true && validId(queue.current_channel) &&
    String(progress.channel_id) === String(queue.current_channel)
    ? { channel_id: queue.current_channel, channel_name: typeof progress.channel_name === 'string' ? progress.channel_name : '' }
    : null
  const single = !preflight && Boolean(checker?.single_channel_check_active || (progress.is_single_channel_check && !progress.stale))
  const checking = Boolean(checker?.checking || checker?.stream_checking_mode || single ||
    queue.queue_size > 0 || queue.in_progress > 0 || queue.current_channel != null)
  const measuring = !paused && checking && (!full ||
    ['quality_checking', 'quality_queueing'].includes(run.stage) || Boolean(checker?.sync_batch_execution_active))
  const useQueue = measuring && !single
  const label = autoResumePending ? 'Full Check · Auto-resume pending' : paused ? 'Full Check paused'
    : run.pause_requested ? 'Pausing Full Check'
      : run.state === 'queued' ? (checking ? 'Queue active · Full Check queued' : 'Full Check queued')
        : preflight ? 'Full Check · Teamarr Preflight' : full ? 'Full Check' : single ? 'Single channel check' : 'Stream Checker queue'

  const completed = (count(queue.completed) ?? 0) + (count(queue.failed) ?? 0)
  const total = completed + (count(queue.in_progress) ?? 0) + (count(queue.queue_size ?? queue.queued) ?? 0)
  const runProgress = run.progress || run
  const quality = paused || run.stage === 'quality_checking'
  // The synchronous queue contains only the remaining channels after a resume.
  // The automation progress callback includes all validated checkpoint rows.
  const cumulative = full && quality && !(measuring && single) && count(runProgress.total) > 0 &&
    count(runProgress.current) != null && runProgress.current <= runProgress.total
  const selecting = full && run.stage === 'quality_queueing' && !paused && !measuring
  const currentBatchOnly = cumulative && useQueue && total > 0 && total < runProgress.total
  const queueProgress = useQueue && total > 0 && !cumulative
  const channelTotal = queueProgress ? total : single && measuring ? 1 :
    quality ? count(runProgress.total) : count(run.counts?.channels_with_periods)
  const channelDone = queueProgress ? completed : quality && !(measuring && single) ? count(runProgress.current) : null
  const channelText = selecting ? 'Selecting channels' : channelTotal == null ? 'Channels unknown' :
    (channelDone == null ? '' : channelDone + '/') + channelTotal + ' channels'
  const percent = selecting ? null : cumulative || queueProgress ? channelDone * 100 / channelTotal :
    measuring && single ? count(progress.percentage) : count(runProgress.percent)
  const streamText = useQueue && count(queue.total_streams_count) != null
    ? (currentBatchOnly ? 'Current batch · ' : '') +
      (count(queue.processed_streams_count) ?? '—') + '/' + queue.total_streams_count + ' streams processed' +
      (count(queue.analyzed_streams_count) != null ? ' · ' + queue.analyzed_streams_count + ' measured' : '')
    : measuring && !preflight && count(progress.total_streams) != null
      ? (count(progress.current_stream) ?? '—') + '/' + progress.total_streams + ' streams this channel'
      : full && count(run.counts?.streams_analyzed) != null ? run.counts.streams_analyzed + ' stream results' : 'Stream count pending'
  const unavailable = stale || !automation || !checker
  const outdated = unavailable || (checking && (checker?.progress_stale || progress.stale))
  // The automation and checker endpoints can be one callback apart. Keep
  // their progress numerators independent and use the fixed totals for the offset.
  const resumedBatch = currentBatchOnly && !outdated && run.state !== 'queued' && !checker?.parallel_checks?.length &&
    validCount(runProgress.total) && validCount(runProgress.current) && validCount(total) && validCount(completed) &&
    runProgress.current >= runProgress.total - total && (queue.total_queued == null || queue.total_queued === total)
    ? { done: completed, total, fullDone: runProgress.current, fullTotal: runProgress.total, before: runProgress.total - total }
    : null
  const limit = queue.channel_overlap_limit
  const overlap = useQueue && (limit == null || (validCount(limit) && limit >= 2 && limit <= 4)) &&
    Boolean(queue.channel_overlap_enabled ?? (limit == null ? run.channel_overlap_enabled : limit > 1))
  const overlapChannels = overlap && full && !outdated && run.state !== 'queued' && !checker?.parallel_checks?.length
    ? preflight ? [] : activeChannels(queue.active_channels, limit ?? 4, queue.channel_overlap_primary_id) : null
  const steadyOverlap = limit != null && overlapChannels !== null
  // Status and progress are polled independently. Never attach a previous
  // channel's counters or account details to the new primary.
  const primaryId = preflight ? null : queue.channel_overlap_primary_id
  const overlapPrimary = overlapChannels?.[0] ?? (steadyOverlap && validId(primaryId)
    ? { channel_id: primaryId, channel_name: String(progress.channel_id) === String(primaryId) &&
        typeof progress.channel_name === 'string' ? progress.channel_name : '' }
    : null)
  const overlapLimit = overlap ? limit ?? Math.max(2, overlapChannels?.length ?? 0) : 1
  return {
    active: Boolean(full || checking), full: Boolean(full), paused, autoResumePending, label,
    unavailable, outdated: Boolean(outdated), checking, measuring, selecting,
    overlap, overlapChannels, overlapLimit, steadyOverlap, overlapPrimary, resumedBatch, preflight,
    channels: channelText, streams: streamText,
    percent: percent == null ? null : Math.max(0, Math.min(100, percent)),
    wait: useQueue ? waitText(queue.wait_reasons) : '',
    timing: paused ? { remaining: autoResumePending ? 'Waiting for Dispatcharr' : 'Paused' }
      : useQueue && !outdated ? queueTiming(queue, now) : { remaining: 'ETA unknown' },
  }
}

// A single visible poller owns both responses, independent of the current route.
export async function readRunStatus(automationAPI, checkerAPI, signal) {
  const options = { signal, timeout: 10000 }
  const [automation, checker] = await Promise.allSettled([
    automationAPI.getStatus(options), loadStreamCheckerPoll(checkerAPI, false, options),
  ])
  const { statusResult, progressResult } = checker.value || {}
  const status = automation.value?.data
  const data = statusResult?.value?.data
  const streamCheckerStatus = data && { ...data, progress: progressResult?.value?.data }
  return { status, streamCheckerStatus }
}
