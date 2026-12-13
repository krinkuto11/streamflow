import { describe, expect, it } from 'vitest'
import { channelPreviewConfig, visibleMatchRequest } from './channelListView.js'

const channel = { id: 8, name: 'A+B', group_id: 3, tvg_id: 'sample' }
const group = { regex_patterns: [{ pattern: '^CHANNEL_NAME', m3u_accounts: [5] }], match_by_tvg_id: true }
const profile = { id: 'a', stream_matching: { match_priority_order: ['regex'] } }
const active = { 8: { automation: { profile_id: 'a' } } }
const profiles = new Map([['a', profile]])

describe('visible match preview requests', () => {
  it('uses the same group rules, active profile and case flag as the full preview', () => {
    const key = visibleMatchRequest([channel], {}, { 3: { matching: group } }, active, profiles, false)
    const expected = channelPreviewConfig(channel, undefined, group, profile, false)
    expect(JSON.parse(key)).toEqual({ channels: [expected], skipped: {} })
    expect(expected).toMatchObject({
      match_priority_order: ['regex'], case_sensitive: false, regex_patterns: group.regex_patterns,
      match_by_tvg_id: true, tvg_id: 'sample', channel_name: 'A+B',
    })
  })

  it('preserves explicit overrides, disabled flags, legacy providers and missing groups', () => {
    const configs = { 8: {}, 9: { enabled: false, regex: ['^Sport'], m3u_accounts: [1, 4], match_by_tvg_id: true } }
    const key = visibleMatchRequest([channel, { ...channel, id: 9 }, { id: 10, channel_group_id: 4 }],
      configs, { 3: { matching: group } }, {}, profiles, true)
    const { channels, skipped } = JSON.parse(key)
    expect(channels).toHaveLength(1)
    expect(channels[0]).toMatchObject({
      channel_id: 9, enabled: false, match_by_tvg_id: true, match_priority_order: ['tvg', 'regex'],
      regex_patterns: [{ pattern: '^Sport', m3u_accounts: [1, 4] }],
    })
    expect(skipped).toEqual({ 8: 'not_configured', 10: 'unavailable' })
  })

  it('only invalidates a request when effective visible rules or the visible set change', () => {
    const other = { ...channel, id: 9, group_id: 6 }
    const key = (overrides = {}) => visibleMatchRequest(
      overrides.visible ?? [channel, other], { 9: { regex_patterns: ['Own'] }, ...overrides.patterns },
      { 3: { matching: group }, ...overrides.groups }, { ...active, ...overrides.active }, profiles,
      overrides.caseSensitive ?? true,
    )
    expect(key({
      visible: [other, { ...channel, streams: [1, 2] }],
      patterns: { 10: group }, groups: { 6: { matching: group }, 7: {} },
      active: { 10: active[8] },
    })).toBe(key())
    expect(key({ groups: { 3: { matching: {} } } })).not.toBe(key())
    expect(key({ patterns: { 8: { regex_patterns: ['Edited'] } } })).not.toBe(key())
    expect(key({ active: { 8: {} } })).not.toBe(key())
    expect(key({ caseSensitive: false })).not.toBe(key())
    expect(key({ visible: [channel] })).not.toBe(key())
  })
})
