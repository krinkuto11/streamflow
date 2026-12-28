export const settingsTabs = {
  general: 'General', connection: 'Connections', automation: 'Automation',
  'run-policy': 'Run Policy', monitoring: 'Monitoring', 'system-health': 'System Health',
}

const general = {
  'refresh-interval': 'EPG refresh interval',
  'udi-refresh-interval': 'UDI cache refresh interval',
}
const connection = {
  base_url: 'Dispatcharr base URL',
  'authentication-mode': 'Dispatcharr authentication, API key and password',
  openstream: 'OpenStream API key',
  openstream_test_url: 'OpenStream test server URL',
  'stream-fetch-page-size': 'Stream fetch page size',
  'stream-fetch-max-workers': 'Stream fetch max workers',
}
const policy = {
  'run-all-due-periods': 'Run all due periods',
  'catch-up-max-periods': 'Catch-up cap',
  'auto-resume-full-check': 'Auto-resume Full Checks after restart',
  'maintenance-window-enabled': 'Maintenance window',
  'allow-channel-overlap': 'Channel overlap (experimental)',
  'maintenance-window-start': 'Maintenance window start',
  'maintenance-window-end': 'Maintenance window end',
  'm3u-refresh-retry-failed': 'Retry failed M3U providers',
  'teamarr-event-window-enabled': 'Teamarr event window',
  'teamarr-event-window-before': 'Pause before event start',
  'teamarr-event-window-after': 'Continue pause after start',
  'playlist-protection': 'Playlist refresh protection',
}
const monitoring = {
  review_duration: 'Review duration',
  record_playback_stability: 'Record Playback Stability',
  playback_poll_interval: 'Playback poll interval',
  playback_retention: 'Playback history retention',
}
const automation = {
  periods: 'Periods', profiles: 'Profiles', 'regular-automation': 'Enable regular automation',
  'case-sensitive-regex': 'Case sensitive regex matching',
}
export const profileFields = {
  m3u_update: { 'configure-m3u_update': 'Playlist Updating / M3U refresh' },
  stream_matching: {
    'configure-stream_matching': 'Stream Matching',
    validate_streams: 'Validate existing streams', preserve_custom_streams: 'Preserve custom streams',
  },
  stream_checking: {
    'configure-stream_checking': 'Stream Checking / Quality Check',
    'adaptive-options': 'Adaptive intervals / stable stream age / full checks',
    'reliability-options': 'Reliability scoring / measurement history and playback stability',
    revive: 'Allow automatic revive', grace_period: 'Grace period',
    remove_dead_streams: 'Remove dead streams from channel', check_all_streams: 'Check all streams in channel',
    require_audio_track: 'Require an audio track', silent_audio_check_enabled: 'Detect silent audio / silence detection',
    loop_check_enabled: 'Loop detection', blank_check_enabled: 'Blank screens / black screens',
    freeze_check_enabled: 'Frozen pictures / freeze detection', provider_stream_limit: 'Provider stream cap',
    s_limit: 'Stream limit per channel', minimum_probe_completion_percent: 'Minimum probe completion (%)',
    'provider-overrides-title': 'Provider overrides', 'minimum-quality': 'Minimum quality requirements / resolution, FPS, bitrate',
    weight_bitrate: 'Bitrate weight', weight_resolution: 'Resolution weight', weight_codec: 'Codec weight',
    weight_fps: 'FPS weight', weight_hdr: 'HDR weight', loop_penalty: 'Loop penalty', prefer_h265: 'Prefer H.265',
  },
  channel_visibility_automation: {
    'configure-channel_visibility_automation': 'Channel visibility',
    visibility_no_regex: 'Hide channels without regex', visibility_no_usable_streams: 'Hide channels without usable streams',
    visibility_recovered: 'Unhide recovered channels',
  },
}
const periodFields = { 'period-catch-up': 'Startup catch-up', 'period-missed-run-grace': 'Missed-run grace' }
export const checkerFields = {
  analysis: {
    ffmpeg_duration: 'FFmpeg duration', timeout: 'Stream timeout', stream_startup_buffer: 'Startup buffer',
    retries: 'Retries', retry_delay: 'Retry delay', bitrate_recheck_enabled: 'Bitrate recheck',
    max_loop_duration: 'Loop probe duration', user_agent: 'User agent',
    hardware_acceleration_enabled: 'Hardware acceleration', hardware_acceleration_mode: 'Hardware mode',
    hardware_acceleration_device: 'Hardware device', hardware_acceleration_fallback: 'CPU fallback',
  },
  queue: { default_queue_start_mode: 'Default queue start', max_channels_per_run: 'Max channels per run' },
  concurrent: {
    concurrent_enabled: 'Concurrent checking', global_limit: 'Global concurrent limit',
    stagger_delay: 'Stagger delay', provider_wait_timeout: 'Provider wait timeout',
  },
  safety: {
    connectivity_guard_enabled: 'Connectivity guard', connectivity_guard_timeout: 'Connectivity guard timeout',
    connectivity_guard_retries: 'Connectivity guard retries', connectivity_guard_retry_backoff: 'Connectivity guard backoff',
    connectivity_guard_stale_recheck: 'Connectivity guard stale recheck',
  },
}
const rootFields = { general, connection, automation, 'run-policy': policy, monitoring }

export function findSection(fields, id) {
  return Object.keys(fields).find(section => Object.hasOwn(fields[section], id))
}

export function settingsLocation(hash) {
  const [id, child, row] = hash.replace(/^#/, '').split('/')
  const legacy = id === 'scheduling' ? 'run-policy' : id === 'connections' ? 'connection' : 'general'
  const tab = findSection(rootFields, id) || (Object.hasOwn(settingsTabs, id) ? id : legacy)
  const pick = id === 'profiles' ? findSection(profileFields, child) : id === 'periods' && Object.hasOwn(periodFields, child)
  const target = findSection(rootFields, id) && !['profiles', 'periods'].includes(id) ? id : null
  return {
    tab, target, pane: id === 'periods' ? 'periods' : 'profiles',
    pick: pick ? child : null,
    label: pick ? (id === 'profiles' ? profileFields[pick][child] : periodFields[child]) : null,
    row: id === 'profiles' && child === 'row' && row ? 'profile-row-' + row : null,
  }
}

export function profilesLocation(id) {
  return id && id !== 'new' ? '/settings#profiles/row/' + encodeURIComponent(id) : '/settings#profiles'
}

function entries(fields, section, path = '/settings#') {
  return Object.entries(fields).map(([id, name]) => ({ name, section, to: path + id }))
}

export function settingCatalog(topics) {
  const results = [
    ...entries(settingsTabs, 'Settings'),
    ...Object.entries(rootFields).flatMap(([tab, fields]) => entries(fields, settingsTabs[tab])),
    ...Object.values(profileFields).flatMap(fields => entries(fields, 'Automation / Profiles', '/settings#profiles/')),
    ...entries(periodFields, 'Automation / Periods', '/settings#periods/'),
    ...Object.values(checkerFields).flatMap(fields => entries(fields, 'Stream Checker', '/stream-checker#')),
    { name: 'Diagnostics and support report', section: 'System Health', to: '/settings#system-health' },
    { name: 'EPG events and auto-create rules', section: 'Scheduling', to: '/scheduling' },
  ]
  const paths = new Set(results.map(item => item.to))
  for (const topic of topics) {
    for (const setting of topic.settings) {
      const to = setting.locationTo
      if (setting.controlType === 'Visible UI setting' && to && !paths.has(to)) {
        results.push({ name: setting.name, section: topic.title, to })
        paths.add(to)
      }
    }
  }
  return results
}

export function searchSettings(catalog, query) {
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  return catalog.filter(({ name, section }) => words.every(word => (name + ' ' + section).toLowerCase().includes(word)))
    .sort((a, b) => Number(b.name.toLowerCase().includes(words[0])) - Number(a.name.toLowerCase().includes(words[0])))
}
