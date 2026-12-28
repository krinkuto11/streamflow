export const getTeamarrConcurrentCheckLimit = ({ editedConfig, status, config } = {}) => {
  const candidates = [
    editedConfig?.max_concurrent_checks,
    status?.config?.max_concurrent_checks,
    config?.max_concurrent_checks,
  ]
  const limit = candidates
    .map(value => Number(value))
    .find(value => Number.isFinite(value) && value > 0)
  return limit || 1
}

export const getTeamarrActiveChecksDetail = ({
  directActiveChecksCount = 0,
  queueActiveChecksCount = 0,
  editedConfig,
  status,
  config,
} = {}) => {
  if (queueActiveChecksCount > 0) {
    return `${directActiveChecksCount} direct, ${queueActiveChecksCount} from queue`
  }
  return `Limit ${getTeamarrConcurrentCheckLimit({ editedConfig, status, config })}`
}

// Historical "queued" events outlive their queue entries. Match the live
// identity and channel, never a reused channel name or a past fixture.
export function getTeamarrItemActivity(event, active = [], queued = []) {
  if (!event?.identity || !event.dispatcharr_channel_id) return null
  const matches = check => check?.identity === event.identity &&
    String(check.dispatcharr_channel_id) === String(event.dispatcharr_channel_id)
  if (active.some(matches)) return 'Checking'
  if (queued.some(matches)) return 'Queued'
  return null
}

export function getTeamarrQueueWait(snapshot) {
  const { view, status, streamCheckerStatus } = snapshot || {}
  const run = status?.run_status
  // Full Check can itself be queued or paused. Its ETA is not the event ETA.
  if (view?.full && !view.paused && !view.unavailable && !view.outdated && !snapshot.stale &&
      run?.state === 'running' && !run.pause_requested && !streamCheckerStatus?.parallel_checks?.length) {
    if (streamCheckerStatus?.sync_batch_execution_active && streamCheckerStatus.queue?.in_progress > 0) {
      return 'Full Check in progress. Active channel checks finish before queued events can start.'
    }
    return 'Waiting for Stream Checker. A Full Check is running.'
  }
  return 'Waiting for Stream Checker.'
}
