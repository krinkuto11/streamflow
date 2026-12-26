export const phases = { before: 'Before Run', after: 'After Run' }
export const triggers = { both: 'Manual and scheduled', manual: 'Manual only', scheduled: 'Scheduled only' }
export const actionTypes = {
  restart: { label: 'Restart container', catalog: 'docker', target: 'Container' },
  wait_healthy: { label: 'Wait for Docker health', catalog: 'docker', target: 'Container' },
  wait_idle: { label: 'Wait for idle playback' },
  delay: { label: 'Delay' },
  check_api: { label: 'Check Dispatcharr API' },
  check_connection: { label: 'Check connection', catalog: 'connections', target: 'Connection' },
  webhook: { label: 'Send Webhook', catalog: 'webhooks', target: 'Webhook' },
}
export const maxSteps = 32
export const isAlias = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(value)

export function newActionId() {
  // randomUUID needs a secure context. getRandomValues is available on plain HTTP too.
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

export function newAction(kind, target) {
  const step = { id: newActionId(), kind, enabled: true, required: true, when: 'both', timeout: 30 }
  if (actionTypes[kind].catalog) step.target = target
  if (kind === 'delay') step.seconds = 5
  return step
}

export function runActionStatus(value) {
  const count = key => (value?.[key] || []).filter(step => step.enabled !== false).length
  return count('before') + ' before · ' + count('after') + ' after'
}

export function actionError(step) {
  if (!Object.hasOwn(actionTypes, step?.kind) || !isAlias(step.id)) return 'Invalid action. Remove and add it again.'
  if (actionTypes[step.kind].catalog && !isAlias(step.target)) return 'Select a configured alias.'
  if (!Object.hasOwn(triggers, step.when ?? 'both')) return 'Select a Full Check trigger.'
  const timeout = step.timeout ?? 30
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > 900) return 'Timeout must be 1–900 whole seconds.'
  if (step.kind === 'delay' && (!Number.isInteger(step.seconds) || step.seconds < 1 || step.seconds > timeout)) {
    return 'Delay must be at least one whole second and fit within the timeout.'
  }
  return null
}

export function validateRunActions(value) {
  for (const [phase, label] of Object.entries(phases)) {
    const list = value?.[phase] ?? []
    if (!Array.isArray(list) || list.length > maxSteps) return label + ' allows up to 32 actions.'
    const seen = new Set()
    for (const [index, step] of list.entries()) {
      const problem = actionError(step) || (seen.has(step.id) && 'Use each shared action once per list.')
      if (problem) return label + ' · Step ' + (index + 1) + ' · ' + problem
      seen.add(step.id)
    }
  }
  return null
}

export function availableSteps(profiles, list) {
  const used = new Set(list.map(item => item.id))
  const steps = []
  for (const profile of profiles) {
    for (const [phase, label] of Object.entries(phases)) {
      for (const item of profile.run_actions?.[phase] || []) {
        if (used.has(item.id) || actionError(item)) continue
        used.add(item.id)
        steps.push({ item, profile: profile.name, phase: label })
      }
    }
  }
  return steps
}

// Preview shared definitions for simultaneous profiles. The backend decides
// which profiles are actually due and validates the whole graph before work.
function sequence(list, trigger) {
  return list.filter(item => item.enabled !== false && (!item.when || item.when === 'both' || item.when === trigger))
}
function sharedKey(item) {
  return item.kind === 'restart' ? 'restart:' + item.target : item.id
}

function conflict(own, other) {
  const ids = new Map()
  const definitions = new Map()
  const previous = new Map()
  for (const list of [own, other]) {
    let last = null
    for (const step of list) {
      const key = sharedKey(step)
      if (ids.has(step.id) && ids.get(step.id) !== key) return 'different targets for the same action'
      ids.set(step.id, key)
      const settings = JSON.stringify([step.kind, step.target, step.timeout ?? 30, step.required !== false, step.seconds])
      if (definitions.has(key) && definitions.get(key) !== settings) return 'different settings for a shared action'
      definitions.set(key, settings)
      if (!previous.has(key)) previous.set(key, new Set())
      if (last && last !== key) previous.get(key).add(last)
      last = key
    }
  }
  const visiting = new Set()
  const done = new Set()
  function cyclic(key) {
    if (done.has(key)) return false
    if (visiting.has(key)) return true
    visiting.add(key)
    for (const predecessor of previous.get(key)) if (cyclic(predecessor)) return true
    visiting.delete(key)
    done.add(key)
    return false
  }
  return [...previous.keys()].some(cyclic) ? 'conflicting order' : null
}

export function sharedWarnings(value, profiles, profileId) {
  const warnings = new Set()
  for (const [phase, label] of Object.entries(phases)) {
    for (const trigger of ['manual', 'scheduled']) {
      const own = sequence(value?.[phase] || [], trigger)
      if (!own.length) continue
      const local = conflict(own, [])
      if (local) {
        warnings.add(label + ' · ' + trigger + ' · This profile has ' + local)
        continue
      }
      for (const profile of profiles) {
        if (String(profile.id) === String(profileId)) continue
        const other = sequence(profile.run_actions?.[phase] || [], trigger)
        if (!other.length) continue
        const problem = conflict(own, other)
        if (problem) warnings.add(label + ' · ' + trigger + ' · ' + profile.name + ' (#' + profile.id + ') · ' + problem)
      }
    }
  }
  return [...warnings]
}
