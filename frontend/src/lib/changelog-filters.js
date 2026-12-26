// Keep the activity page and filters when opening a run or using browser Back.
const fields = ['scope', 'run_id', 'baseline_id', 'category', 'change', 'provider_id', 'profile_id', 'channel_id', 'from', 'to']

export function updateQuery(params, changes) {
  const next = new URLSearchParams(params)
  for (const [key, value] of Object.entries(changes)) {
    if (value == null || value === '' || value === 'all') next.delete(key)
    else next.set(key, String(value))
  }
  return next
}

export function isComparison(params) {
  return params.get('compare') === '1' || fields.some(key => params.has(key))
}

export function compareQuery(params, changes = {}) {
  const next = updateQuery(params, { compare: 1, result_page: null, ...changes })
  if ('days' in changes && !params.has('activity_days')) next.set('activity_days', params.get('days') || '')
  if ('run_id' in changes) {
    if (!('baseline_id' in changes)) next.delete('baseline_id')
    next.delete('scope')
  }
  if ('scope' in changes || 'from' in changes || 'to' in changes || 'days' in changes) {
    next.delete('run_id')
    next.delete('baseline_id')
  }
  return next
}

export function pinnedComparisonChanges(query, run, values) {
  const switching = ['run_id', 'scope', 'days', 'from', 'to'].some(key => key in values)
  return run && !query.run_id && !switching ? { run_id: run.id, ...values } : values
}

export function activityQuery(params) {
  const next = new URLSearchParams(params)
  for (const field of [...fields, 'compare', 'result_page']) next.delete(field)
  return params.has('activity_days') ? updateQuery(next, { days: params.get('activity_days'), activity_days: null }) : next
}

export function comparisonParams(params) {
  const result = { days: params.get('days') || '7', page: params.get('result_page') || '1' }
  for (const field of fields) if (params.get(field)) result[field] = params.get(field)
  return result
}
