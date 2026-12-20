import { formatDuration } from './time-format.js'

const reasons = {
  id_list_unavailable: 'Dispatcharr did not return both ID lists.',
  invalid_batch: 'Dispatcharr returned inconsistent records.',
  hidden_channels_unavailable: 'Some managed hidden channels could not be verified.',
  incomplete_inventory: 'Channel or stream data is incomplete.',
  inventory_changed: 'The inventory changed during the update.',
  not_configured: 'Check the Dispatcharr connection settings.',
  full_refresh_failed: 'The required full refresh failed.',
}

export function getInventoryWarning(sync) {
  if (!sync?.degraded) return null
  const reason = reasons[sync.reason] || 'The latest incremental update failed.'
  const age = Number.isFinite(sync.age_seconds)
    ? ` The last successful inventory check was ${formatDuration(sync.age_seconds)} ago.`
    : ''
  return `${reason} StreamFlow kept the previous cache.${age} It will retry on the next eligible sync. To retry now, open System and maintenance and choose Reload UDI.`
}
