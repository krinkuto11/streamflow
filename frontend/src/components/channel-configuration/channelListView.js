const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

export const CHANNEL_SORT_OPTIONS = [
  { key: 'channel_number', label: 'Channel number' },
  { key: 'name', label: 'Channel name' },
  { key: 'streams', label: 'Assigned streams' },
]

// View changes can supersede a slow preview, but its server-side work continues.
// Run one scan at a time and skip queued views that are no longer displayed.
export function createMatchCountRunner() {
  let pending = Promise.resolve()
  return (request, isCancelled) => {
    pending = pending.catch(() => {}).then(() => isCancelled() ? null : request())
    return pending
  }
}

// Keep the full preview and visible counts on the same effective rules. An explicit
// channel config, even an empty one, overrides the group in RegexChannelMatcher.
export function channelPreviewConfig(channel, channelConfig, groupConfig, profile, caseSensitive) {
  const config = channelConfig ?? groupConfig ?? {}
  const order = profile?.stream_matching?.match_priority_order
  return {
    channel_id: channel.id,
    channel_name: channel.name || config.name || '',
    tvg_id: channel.tvg_id || null,
    enabled: config.enabled !== false,
    match_by_tvg_id: Boolean(config.match_by_tvg_id),
    regex_patterns: config.regex_patterns ?? (config.regex || []).map(pattern => ({
      pattern,
      m3u_accounts: config.m3u_accounts || null,
    })),
    match_priority_order: order?.length ? order : ['tvg', 'regex'],
    case_sensitive: caseSensitive,
  }
}

// Only effective, visible settings should invalidate an in-flight API request.
// Sorting the same page in a different order does not change any count.
export function visibleMatchRequest(visible, patterns, groups, activeProfiles, profilesById, caseSensitive) {
  const channels = []
  const skipped = {}
  for (const channel of [...visible].sort((a, b) => a.id - b.id)) {
    const groupId = channel.group_id ?? channel.channel_group_id
    const profileId = activeProfiles[channel.id]?.automation?.profile_id
    const config = channelPreviewConfig(
      channel, patterns[channel.id], groups[groupId]?.matching, profilesById.get(String(profileId)), caseSensitive,
    )
    if (config.regex_patterns.length || (config.match_by_tvg_id && config.tvg_id)) {
      channels.push(config)
    } else {
      const missing = patterns[channel.id] == null && groupId != null && !groups[groupId]
      skipped[channel.id] = missing ? 'unavailable' : 'not_configured'
    }
  }
  return JSON.stringify({ channels, skipped })
}

export function matchesProfileFilter(activeProfile, profileFilter) {
  if (profileFilter === 'all') return true
  // An unresolved or failed lookup must never be presented as "No profile".
  if (!activeProfile?.automation || activeProfile.error) return false
  const id = activeProfile.automation.profile_id
  return profileFilter === 'none' ? id == null : String(id) === profileFilter
}

function channelNumber(channel) {
  const value = channel.channel_number
  if (value == null || String(value).trim() === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

export function sortChannelList(channels, sort, sortByGroup = false, groupsById = new Map()) {
  return [...channels].sort((a, b) => {
    if (sortByGroup) {
      const group = collator.compare(groupsById.get(String(a.channel_group_id))?.name || '', groupsById.get(String(b.channel_group_id))?.name || '')
      if (group) return group
    }
    const key = sort.key === 'custom' && sortByGroup ? 'channel_number' : sort.key
    const direction = sort.direction === 'desc' ? -1 : 1
    if (key === 'name') return direction * collator.compare(a.name || '', b.name || '')
    if (key === 'streams') return direction * ((a.streams?.length ?? 0) - (b.streams?.length ?? 0))
    if (key === 'channel_number') {
      const first = channelNumber(a)
      const second = channelNumber(b)
      // Missing channel numbers stay last in both directions; zero is a valid number.
      if (first == null || second == null) return first == null ? (second == null ? 0 : 1) : -1
      return direction * (first - second)
    }
    return 0
  })
}
