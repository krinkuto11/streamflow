import { runLocation } from './analytics.js'

const checks = {
  automation_run: 'Automation',
  single_channel_check: 'Channel check',
  batch_stream_check: 'Batch check',
}
const outcomes = {
  completed: 'Completed', completed_degraded: 'Completed with warnings',
  aborted: 'Stopped', failed: 'Failed',
}
const warnings = {
  invalid_api_key: 'Dispatcharr rejected the API key',
  login_failed: 'Dispatcharr password login failed',
  admin_required: 'Dispatcharr required administrator access',
  cooldown: 'Dispatcharr requests were temporarily delayed',
  watcher_limit: 'Shadow Monitor reached its limit and skipped channels',
}
const positive = value => Number.isSafeInteger(value) && value > 0
const validDate = value => positive(value) && value <= 8640000000000000

// Construct text and destinations here. Never render service messages or stored data.
export function notificationItems(feed) {
  const items = new Map()
  if (Array.isArray(feed?.runs)) {
    for (const run of feed.runs.slice(0, 20)) {
      if (!positive(run?.id) || !validDate(run.at) ||
          typeof run.kind !== 'string' || !Object.hasOwn(checks, run.kind) ||
          typeof run.outcome !== 'string' || !Object.hasOwn(outcomes, run.outcome)) continue
      const key = 'run:' + run.id + ':' + run.at
      items.set(key, {
        key, at: run.at, title: checks[run.kind] + ' #' + run.id + ' · ' + outcomes[run.outcome],
        action: 'View run', to: runLocation(run.id), outcome: run.outcome,
        warning: run.outcome === 'completed_degraded' || run.outcome === 'failed',
      })
    }
  }
  if (Array.isArray(feed?.warnings)) {
    for (const event of feed.warnings.slice(0, Object.keys(warnings).length)) {
      if (!validDate(event?.at) || !validDate(event.first) || event.first > event.at ||
          typeof event.kind !== 'string' || !Object.hasOwn(warnings, event.kind)) continue
      const key = event.kind + ':' + event.first
      const connection = event.kind !== 'watcher_limit'
      items.set(key, {
        key, at: event.at, title: warnings[event.kind], warning: true, connection,
        repeats: positive(event.count) && event.count > 1 ? Math.min(9999, event.count) : 0,
        action: connection ? 'Connection settings' : 'Watcher limit',
        to: connection ? '/settings#connection' : '/shadow-monitor#max_concurrent_watchers',
      })
    }
  }
  return [...items.values()].sort((a, b) => b.at - a.at)
}

export const readKey = 'streamflow.notifications.read.v1'
const marker = /^(?:run:[1-9]\d{0,15}|invalid_api_key|admin_required|login_failed|cooldown|watcher_limit):[1-9]\d{0,15}$/

export function readMarkers() {
  try {
    const raw = localStorage.getItem(readKey)
    const saved = raw?.length <= 4096 ? JSON.parse(raw) : null
    if (Array.isArray(saved)) return saved.filter(key => typeof key === 'string' && marker.test(key)).slice(-48)
  } catch { /* unavailable or malformed browser storage */ }
  return []
}

export function markRead(current, keys, visible = []) {
  const known = new Set([...current, ...readMarkers(), ...keys])
  // Keep markers for long-lived warnings even as new reports replace older runs.
  for (const key of [...visible, ...keys]) {
    if (known.delete(key)) known.add(key)
  }
  const updated = [...known].filter(key => marker.test(key)).slice(-48)
  try { localStorage.setItem(readKey, JSON.stringify(updated)) } catch { /* session only */ }
  return updated
}
