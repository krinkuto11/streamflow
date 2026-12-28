export const settingsSections = {
  scheduling: 'Data refresh',
  connection: 'Dispatcharr',
  openstream: 'OpenStream',
  automation: 'Run Policy',
  monitoring: 'Monitoring',
  playback: 'Playback Stability',
}

// Keep test status tied to a single invocation, including the case where a
// credential is edited and changed back before the original promise resolves.
export function connectionTestReducer(state, action) {
  switch (action.type) {
    case 'testing': return { request: action.request, pending: true }
    case 'done':
      return action.request === state?.request ? { result: action.result } : state
    case 'edited': return state ? { stale: true } : null
    case 'clear': return null
    default: return state
  }
}

export function editableSettings(section, data) {
  if (section === 'connection') return { ...data, auth_mode: data.auth_mode || 'credentials', api_key: '', password: '' }
  if (section === 'openstream') return { ...data, api_key: '', clear_api_key: false }
  return data
}

// One control and one review item, even though the API retains the original
// opt-in switch. Older enabled configurations admitted up to two channels.
export function channelOverlapLimit(rules) {
  return rules.allow_channel_overlap === true ? rules.channel_overlap_limit ?? 2 : 1
}

export function channelOverlapPolicy(limit) {
  return limit === 1 ? { allow_channel_overlap: false }
    : { allow_channel_overlap: true, channel_overlap_limit: limit }
}

const overlapLabel = limit => limit === 1 ? '1 channel (off)' : limit + ' channels'

const fieldLabels = {
  m3u_refresh_wait: 'Retry failed M3U providers',
  epg_schedule: 'EPG refresh interval',
  udi_refresh_schedule: 'UDI refresh interval',
  catch_up_max_periods_per_cycle: 'Catch-up cap',
  auto_resume_full_check: 'Auto-resume Full Checks after restart',
  enabled: 'Record playback stability',
  api_key: 'API key',
  clear_api_key: 'Remove saved API key',
  test_url: 'Test server URL',
  base_url: 'Base URL',
  auth_mode: 'Authentication',
}

function describe(section, field, value) {
  // Connection data and arbitrary objects can include credentials or URLs.
  if (section === 'connection' || section === 'openstream') return null
  if (field === 'm3u_refresh_wait') return value?.retry_failed_providers ? 'On' : 'Off'
  if (field === 'udi_refresh_schedule' || field === 'epg_schedule') {
    if (!value) return 'Off'
    return value.type === 'interval' ? value.value + ' min' : 'Custom schedule'
  }
  if (typeof value === 'boolean') return value ? 'On' : 'Off'
  if (value == null || value === '') return 'Unset'
  return typeof value === 'object' ? null : String(value)
}

export function settingsChanges(saved, draft) {
  return Object.keys(settingsSections).flatMap(section => {
    if (!saved[section] || !draft[section]) return []
    return Object.keys(draft[section]).flatMap(field => {
      if (section === 'automation' && field === 'channel_overlap_limit') return []
      if (section === 'automation' && field === 'allow_channel_overlap') {
        const from = channelOverlapLimit(saved[section])
        const to = channelOverlapLimit(draft[section])
        return from === to ? [] : [{
          section, field, label: 'Channel overlap (experimental)', from: overlapLabel(from), to: overlapLabel(to),
        }]
      }
      const current = draft[section][field]
      const original = saved[section][field]
      if (JSON.stringify(original) === JSON.stringify(current)) return []
      return [{
        section, field, label: fieldLabels[field] || field.replaceAll('_', ' '),
        from: describe(section, field, original),
        to: describe(section, field, current),
      }]
    })
  })
}

export function changedFields(changes, section, data) {
  const patch = Object.fromEntries(changes.filter(item => item.section === section).map(({ field }) => [field, data[field]]))
  if (section === 'automation' && Object.hasOwn(patch, 'allow_channel_overlap')) {
    Object.assign(patch, channelOverlapPolicy(channelOverlapLimit(data)))
  }
  return patch
}

export function settingsErrors(draft) {
  const rules = draft.automation
  const errors = []
  const checkNumber = (value, min, max, label, step = 1) => {
    if (value != null && (!Number.isInteger(value) || value < min || value > max || value % step !== 0)) {
      errors.push(label + ' must be between ' + min + ' and ' + max + (step > 1 ? ' in steps of ' + step : '') + '.')
    }
  }
  checkNumber(draft.scheduling?.epg_schedule?.value, 1, 1440, 'General — EPG interval')
  checkNumber(draft.scheduling?.udi_refresh_schedule?.value, 0, 720, 'General — UDI interval', 15)
  checkNumber(draft.connection?.stream_fetch_page_size, 100, 10000, 'Dispatcharr stream page size')
  checkNumber(draft.connection?.stream_fetch_max_workers, 1, 20, 'Dispatcharr stream workers')
  checkNumber(rules?.catch_up_max_periods_per_cycle, 0, 50, 'Run Policy — catch-up cap')
  if (rules?.allow_channel_overlap) checkNumber(rules.channel_overlap_limit, 2, 4, 'Run Policy — channel overlap')
  checkNumber(rules?.teamarr_event_window_before_minutes, 0, 1440, 'Run Policy — pause before events')
  checkNumber(rules?.teamarr_event_window_after_minutes, 0, 1440, 'Run Policy — pause after events')
  if (rules?.maintenance_window_start === '' || rules?.maintenance_window_end === '' ||
      (rules?.maintenance_window_enabled && (rules.maintenance_window_start || '02:00') === (rules.maintenance_window_end || '04:00'))) {
    errors.push('Run Policy — choose different start and end times for the maintenance window.')
  }
  if (draft.monitoring && !(draft.monitoring.review_duration >= 1)) errors.push('Monitoring — enter at least one second for review duration.')
  if (draft.playback) {
    const { poll_interval_seconds: poll, retention_days: days } = draft.playback
    if (!Number.isInteger(poll) || poll < 5 || poll > 60) errors.push('Monitoring — polling must be between 5 and 60 seconds.')
    if (!Number.isInteger(days) || days < 1 || days > 30) errors.push('Monitoring — history retention must be between 1 and 30 days.')
  }
  return errors
}
