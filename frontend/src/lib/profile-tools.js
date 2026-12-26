// Explicitly copy profile configuration, never IDs, assignments, runtime data or actions.
const sections = ['enabled', 'parallel_checks', 'm3u_update', 'stream_matching',
  'stream_checking', 'scoring_weights', 'channel_visibility_automation']

export function duplicateProfile(source) {
  const copy = { name: source.name + ' (copy)', description: source.description || '' }
  for (const key of sections) {
    if (Object.hasOwn(source, key)) copy[key] = structuredClone(source[key])
  }
  return copy
}

export function profileCreatedId(data) {
  // Current create endpoint returns a JSON string. Support the legacy object shape too.
  return data?.id ?? (['string', 'number'].includes(typeof data) ? String(data) : null)
}

function display(value) {
  if (value === undefined) return 'Not set'
  if (value === true) return 'On'
  if (value === false) return 'Off'
  if (value === '') return 'Empty'
  return JSON.stringify(value)
}

function fields(profile) {
  const rows = new Map()
  function visit(path, value) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      for (const [key, child] of Object.entries(value)) visit([...path, key], child)
    } else {
      rows.set(path.join('.'), value)
    }
  }
  for (const key of sections) {
    if (Object.hasOwn(profile, key)) visit([key], profile[key])
  }
  return rows
}

export function profileComparison(first, second, differencesOnly) {
  const left = fields(first)
  const right = fields(second)
  const rows = []
  for (const path of [...new Set([...left.keys(), ...right.keys()])].sort()) {
    const a = display(left.get(path))
    const b = display(right.get(path))
    if (differencesOnly && a === b) continue
    const label = path.split('.').map(part => part.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase())).join(' / ')
    rows.push({ path, label, left: a, right: b, changed: a !== b })
  }
  return rows
}
