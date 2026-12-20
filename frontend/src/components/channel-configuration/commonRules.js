// Keep the exact playlist scope from the server. An absent scope cannot be
// interpreted as "all" if a newer UI encounters an older backend.
export function selectionPayload(selectedChannels, rules) {
  const ids = new Set(Array.from(selectedChannels, String))
  const selected = []
  for (const { pattern, m3u_accounts, channel_ids } of rules) {
    if (m3u_accounts === undefined) throw new Error('Missing playlist scope')
    const channels = [...new Set(channel_ids.map(String))].filter(id => ids.has(id))
    if (channels.length) selected.push({ pattern, m3u_accounts, channel_ids: channels })
  }
  if (!selected.length) throw new Error('Empty rule selection')
  return { channel_ids: [...ids], selected_patterns: selected }
}

export function changeNotice(data) {
  const { success_count: changed, failed_count: failed = 0, total_channels: total } = data
  const skipped = data.skipped_count ?? total - changed - failed
  const errors = data.failed_channels?.map(channel => channel.channel_id) ?? []
  return {
    title: failed ? 'Some changes failed' : changed ? 'Changes saved' : 'No changes saved',
    description: `${changed} updated, ${failed} failed, ${skipped} skipped.`
      + (errors.length ? ` Failed channels (${errors.slice(0, 10).join(', ')}${errors.length > 10 ? ', …' : ''}).` : ''),
    variant: failed || !changed ? 'destructive' : 'default',
  }
}

export function playlistLabel(rule, accounts) {
  if (!rule.m3u_accounts?.length) return 'All playlists'
  return rule.m3u_accounts.map(id => {
    const account = accounts.find(item => String(item.id) === String(id))
    return account ? `${account.name} (#${id})` : `#${id}`
  }).join(', ')
}
