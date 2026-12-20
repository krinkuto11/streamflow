import { describe, expect, it } from 'vitest'
import { changeNotice, playlistLabel, playlistPreview, selectionPayload } from './commonRules.js'

describe('common rule selection', () => {
  it('sends one scoped selection for intersecting channel IDs only', () => {
    expect(selectionPayload(new Set([1, '1', 2]), [
      { pattern: 'A', channel_ids: [1, '1', 3], m3u_accounts: [8], count: 2 },
      { pattern: 'B', channel_ids: ['1', '2'], m3u_accounts: null },
      { pattern: 'C', channel_ids: [3], m3u_accounts: [] },
    ])).toEqual({
      channel_ids: ['1', '2'],
      selected_patterns: [
        { pattern: 'A', channel_ids: ['1'], m3u_accounts: [8] },
        { pattern: 'B', channel_ids: ['1', '2'], m3u_accounts: null },
      ],
    })
  })

  it('refuses empty selections or responses without scope', () => {
    expect(() => selectionPayload([1], [])).toThrow()
    expect(() => selectionPayload([1], [{ pattern: 'A', channel_ids: [1] }])).toThrow()
  })

  it('distinguishes providers with the same name and unknown IDs', () => {
    const accounts = [{ id: 2, name: 'News' }, { id: 3, name: 'News' }]
    expect(playlistLabel({ m3u_accounts: [2, 3, 5] }, accounts)).toBe('News (#2), News (#3), #5')
    expect(playlistLabel({ m3u_accounts: [] }, accounts)).toBe('All playlists')
  })

  it('reports partial failures, skipped channels and zero success', () => {
    const partial = changeNotice({ success_count: 2, failed_count: 1, total_channels: 4, failed_channels: [{ channel_id: 7 }] })
    expect(partial.description).toContain('2 updated, 1 failed, 1 skipped')
    expect(partial.description).toContain('7')
    expect(partial.variant).toBe('destructive')
    expect(changeNotice({ success_count: 0, total_channels: 1 }).variant).toBe('destructive')
    expect(changeNotice({ success_count: 1, total_channels: 1 }).variant).toBe('default')
    const stale = changeNotice({ success_count: 1, total_channels: 2, stale_channels: [4] })
    expect(stale.variant).toBe('destructive')
    expect(stale.description).toContain('1 changed during editing')
  })

  it('distinguishes existing and future playlists, including a change to all', () => {
    const accounts = [{ id: 2, name: 'News' }, { id: 3, name: 'News' }]
    const change = { m3u_accounts: [2], new_m3u_accounts: [3] }
    expect(playlistPreview(change, accounts)).toBe('Before News (#2) → After News (#3)')
    expect(playlistPreview({ ...change, new_m3u_accounts: [] }, accounts)).toBe('Before News (#2) → After All playlists')
    expect(playlistPreview({ ...change, new_m3u_accounts: [2] }, accounts)).toBe('News (#2)')
  })
})
