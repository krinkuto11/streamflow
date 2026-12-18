export const providerChecks = [
  ['blank_check_enabled', 'Blank screens'],
  ['freeze_check_enabled', 'Frozen pictures'],
  ['silent_audio_check_enabled', 'Silent audio'],
  ['audio_health_enabled', 'Audio health'],
  ['require_audio_track', 'Require an audio track'],
  ['bitrate_recheck_enabled', 'Bitrate recheck'],
]

export const providerNumbers = [
  { key: 'ffmpeg_duration', label: 'Sample (s)', min: 5, max: 120 },
  { key: 'timeout', label: 'Timeout (s)', min: 5, max: 120 },
  { key: 'retries', label: 'Retries', min: 0, max: 5 },
]

export function providerScopeError(overrides, scope) {
  if (typeof scope !== 'string' || !/^[a-f0-9]{64}$/.test(scope)) {
    return 'StreamFlow could not verify the current Dispatcharr connection. Reload this profile after reconnecting.'
  }
  if (Object.keys(overrides.accounts ?? {}).length && overrides.scope !== scope) {
    return 'These assignments belong to a different or unverified Dispatcharr connection. Clear them to choose providers on this connection.'
  }
  return null
}

export function providerRows(accounts) {
  const rows = new Map()
  for (const { id, name } of accounts) {
    if (typeof id !== 'string' && !Number.isSafeInteger(id)) continue
    const key = String(id)
    if (/^[1-9]\d*$/.test(key)) rows.set(key, name || 'Unnamed provider')
  }
  return rows
}

// Keep active edits when extending the selection. Without edits, show the
// selected providers' shared settings or ask for an explicit replacement.
export function toggleProvider(draft, id, assignments) {
  const current = draft?.ids ?? []
  const ids = current.includes(id) ? current.filter(key => key !== id) : [...current, id]
  if (!ids.length) return null
  if (draft?.dirty) return { ...draft, ids }
  const first = assignments[ids[0]] ?? { mode: 'standard' }
  const shared = ids.every(key => {
    const other = assignments[key] ?? { mode: 'standard' }
    return Object.keys(first).length === Object.keys(other).length &&
      Object.keys(first).every(field => first[field] === other[field])
  })
  return { ids, settings: shared ? first : {}, dirty: false }
}

export function validateProviderNumber(value, { min, max }) {
  if (value === undefined || value === '') return true
  return /^\d+$/.test(String(value)) && Number(value) >= min && Number(value) <= max
}

export function prepareProviderOverride(settings) {
  if (settings.mode === 'standard') return { value: null }
  if (settings.mode === 'basic') return { value: { mode: 'basic' } }
  if (settings.mode !== 'custom') return { error: 'Choose a mode to replace the different settings in this selection.' }

  const value = { mode: 'custom' }
  for (const [key] of providerChecks) {
    if (typeof settings[key] === 'boolean') value[key] = settings[key]
  }
  for (const field of providerNumbers) {
    const raw = settings[field.key]
    if (!validateProviderNumber(raw, field)) {
      return { error: `Enter a whole number from ${field.min} to ${field.max} for ${field.label}.` }
    }
    if (raw !== undefined && raw !== '') value[field.key] = Number(raw)
  }
  if (['cpu', 'configured'].includes(settings.hardware_acceleration)) {
    value.hardware_acceleration = settings.hardware_acceleration
  }
  if (Object.keys(value).length === 1) {
    return { error: 'Choose at least one custom setting or select Standard to inherit everything.' }
  }
  return { value }
}

export function applyProviderOverride(overrides, scope, ids, value) {
  if (providerScopeError(overrides, scope)) return overrides
  const accounts = { ...overrides.accounts }
  for (const id of ids) {
    if (!/^[1-9]\d*$/.test(id)) continue
    if (value === null) delete accounts[id]
    else accounts[id] = { ...value }
  }
  return Object.keys(accounts).length ? { scope, accounts } : {}
}
