import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import StatsDashboard from '@/pages/StatsDashboard.jsx'
import { api } from '@/services/api.js'
import { checkerFields, findSection, settingsLocation } from '@/lib/settings-navigation.js'
import { analyticsTab, changeFilters } from '@/lib/analytics.js'
import { fetchRecommendations, RecommendationList } from './Recommendations.jsx'

const examples = {
  capacity: { limit: 'global' }, failed: { provider_id: 7, hits: 8, samples: 20, affected_runs: 2 },
  blank: { provider_id: 8, hits: 4, samples: 20, affected_runs: 3 }, schedules: { period_id: 4, events: 2 },
  backup: { channel_id: 6, reason: 'failed_alternatives' }, duration: { run_id: 34, seconds: 7500 },
}
const data = {
  checks: 3, full_checks: 2, from_day: '2026-01-01', to_day: '2026-01-07',
  items: Object.entries(examples).map(([kind, row]) => ({
    kind, status: 'review', threshold: 'Rule for ' + kind, sample: 'Sample for ' + kind, matches: 1,
    run_id: ['capacity', 'backup'].includes(kind) ? 34 : null, examples: [row],
  })),
}
const render = report => renderToStaticMarkup(<MemoryRouter><RecommendationList data={report} /></MemoryRouter>)

afterEach(() => vi.restoreAllMocks())

describe('Recommendations', () => {
  it('distinguishes a busy checker account from external usage and global workers', () => {
    const updated = data.items.map(item => item.kind === 'capacity'
      ? { ...item, examples: [{ limit: 'checker' }] } : item)
    const card = render({ ...data, items: updated }).split('</article>')[0]
    expect(card).toContain('Capacity waits')
    expect(card).toContain('Other checks were using the available account slots')
    expect(card).toContain('/settings#periods')
    expect(card).not.toContain('provider_wait_timeout')
  })

  it('only mounts the review on its own tab and does not present unrelated date filters', () => {
    const current = new URLSearchParams('tab=providers&provider_id=7&days=30&issue=failed&page=2')
    const query = changeFilters(current, { tab: 'recommendations' })
    expect(query.toString()).toBe('tab=recommendations')
    expect(analyticsTab(query)).toBe('recommendations')
    const page = path => renderToStaticMarkup(<MemoryRouter initialEntries={[path]}><StatsDashboard /></MemoryRouter>)
    expect(page('/stats')).not.toContain('Reviewing the last seven UTC days')
    const active = page('/stats?' + query)
    expect(active).toContain('Reviewing the last seven UTC days')
    expect(active).not.toContain('Analytics date range')
  })

  it('links evidence and real setting destinations without displaying controls to apply changes', () => {
    const html = render(data)
    expect(html).toContain('6 of 6 topics to review')
    expect(html).toContain('2026-01-01 – 2026-01-07 UTC')
    expect(html).toContain('Channel #6')
    expect(html).toContain('All alternatives failed')
    expect(html).toContain('8 of 20 affected (40.0%)')
    expect(html).toContain('/changelog?run_id=34')
    expect(html).toContain('provider_id=7&amp;issue=failed')
    expect(html).toContain('provider_id=8&amp;issue=blank')
    expect(html).toContain('Period #4')
    expect(html).not.toContain('Apply')
    for (const { kind } of data.items) {
      expect(html).toContain('Rule for ' + kind)
      expect(html).toContain('Sample for ' + kind)
    }
    for (const id of ['provider-overrides-title', 'blank_check_enabled', 'configure-stream_matching']) {
      const hash = '#profiles/' + id
      expect(html).toContain('/settings' + hash)
      expect(settingsLocation(hash).pick).toBe(id)
    }
    expect(html).toContain('/settings#periods')
    expect(html).toContain('/stream-checker#global_limit')
    expect(html).toContain('/stream-checker#ffmpeg_duration')
    for (const id of ['global_limit', 'provider_wait_timeout', 'ffmpeg_duration']) {
      expect(findSection(checkerFields, id)).toBeTruthy()
    }
  })

  it('shows missing evidence separately and withholds action suggestions when evidence is weak', () => {
    const items = data.items.map((row, i) => ({
      ...row, examples: [], matches: 0, status: i ? 'insufficient' : 'clear',
    }))
    const html = render({ ...data, items, report_unavailable: true })
    expect(html).toContain('0 of 6 topics to review')
    expect(html).toContain('Insufficient data for 5')
    expect(html).toContain('Below threshold')
    expect(html).toContain('Insufficient data')
    expect(html).toContain('too large to inspect')
    expect(html).toContain('/stream-checker#provider_wait_timeout')
    expect(html).not.toContain('Stagger their start times')
  })

  it('reads with a cancellable GET and rejects missing topics instead of reporting all clear', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValueOnce({ data }).mockResolvedValueOnce({ data: { items: [] } })
    const { signal } = new AbortController()
    await expect(fetchRecommendations(signal)).resolves.toEqual(data)
    expect(get).toHaveBeenCalledWith('/analytics/recommendations', { signal })
    await expect(fetchRecommendations(signal)).rejects.toThrow('Invalid recommendations')
  })
})
