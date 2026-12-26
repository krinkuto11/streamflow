export const issueNames = {
  working: 'Working', failed: 'Failed', quality: 'Quality issues',
  silence: 'Silence', blank: 'Black screen', freeze: 'Frozen picture', unchecked: 'Unverified',
}

const providerKeys = ['days', 'provider_id', 'compare_id', 'date', 'issue', 'run_id', 'page']

export function analyticsTab(params) {
  const tab = params.get('tab')
  if (['providers', 'channels', 'overview', 'recommendations'].includes(tab)) return tab
  if (params.get('channel_id')) return 'channels'
  if (params.get('days') === '30' || providerKeys.slice(1).some(key => params.get(key))) return 'providers'
  return 'overview'
}

export function changeFilters(params, patch) {
  const next = new URLSearchParams(params)
  for (const [key, value] of Object.entries(patch)) {
    if (value) next.set(key, value)
    else next.delete(key)
  }
  if (!patch.page) next.delete('page')
  if (patch.days || patch.run_id) next.delete('date')
  if (patch.tab) {
    if (patch.tab !== 'providers') {
      for (const key of providerKeys.slice(1)) next.delete(key)
      next.delete('metric')
      if (next.get('days') === '30') next.set('days', '7')
    } else if (next.get('days') === '1') next.set('days', '7')
    if (patch.tab !== 'channels') next.delete('channel_id')
    if (patch.tab === 'recommendations') next.delete('days')
  }
  if (!next.get('provider_id') || next.get('provider_id') === next.get('compare_id')) next.delete('compare_id')
  return next
}

export function providerRequest(params) {
  const query = new URLSearchParams()
  for (const key of providerKeys) if (params.get(key)) query.set(key, params.get(key))
  if (query.get('days') !== '30') query.set('days', '7')
  return '/analytics/providers?' + query
}

export function runLocation(id, filters = {}) {
  const query = new URLSearchParams({ run_id: String(id) })
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value)
  return '/changelog?' + query
}

export function providerLabel(item) {
  return (item.name || 'Account') + ' (#' + item.id + ')'
}

export function providerSeries(provider, from, days, metric) {
  const points = new Map(provider.trend.map(row => [row.day, row[metric]]))
  const start = Date.parse(from + 'T00:00:00Z')
  return Array.from({ length: days }, (_, i) => {
    const day = new Date(start + i * 86400000).toISOString().slice(0, 10)
    return { day, value: points.get(day) ?? null }
  })
}

export function matchingChannels(channels, query, selected) {
  const search = query.trim().toLowerCase()
  const matches = []
  let current = null
  for (const channel of channels) {
    const id = String(channel.id)
    if (id === selected) current = channel
    if (('#' + id + ' ' + channel.name).toLowerCase().includes(search)) matches.push(channel)
  }
  const visible = matches.slice(0, 100)
  if (current && !visible.includes(current)) visible.unshift(current)
  return { visible, total: matches.length }
}
