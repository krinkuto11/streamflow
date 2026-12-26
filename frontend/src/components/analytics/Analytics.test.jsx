import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import StatsDashboard from '@/pages/StatsDashboard.jsx'
import { analyticsTab, changeFilters, matchingChannels, providerRequest, providerSeries, runLocation } from '@/lib/analytics.js'
import { ChannelAnalytics, channelPoints } from './ChannelAnalytics.jsx'
import { DailyChart, ProviderReport } from './ProviderAnalytics.jsx'

const date = '2026-01-03'
const counts = {
  success_rate: 50, measured: 2, working: 1, failed: 1, quality: 0, unchecked: 4, measured_days: 1,
  avg_wait_s: 0.1, wait_samples: 1, retries: 0, retry_samples: 2, silence: 1, silence_samples: 2,
  blank: null, blank_samples: 0, freeze: 0, freeze_samples: 1,
}
const provider = { name: 'Sample', id: 8, periods: { 7: counts, 30: counts }, trend: [{ day: date, ...counts }] }
const report = {
  providers: [provider, { ...provider, id: 9 }], from_day: '2026-01-01', to_day: '2026-01-07', days: 7,
  observed_days: 1, unassigned: 2, page: 1, page_size: 30, matches: 2,
  runs: [{ run_id: 3, provider_id: 8, retained: true, day: date, ...counts },
    { run_id: 2, provider_id: 9, retained: false, day: date, ...counts }],
}

describe('Analytics views', () => {
  it('reads shareable filters, switches the retention window and resets incompatible filters', () => {
    const params = new URLSearchParams('provider_id=8&compare_id=9&days=30&issue=silence&page=2&date=' + date)
    expect(analyticsTab(params)).toBe('providers')
    expect(providerRequest(params)).toContain('provider_id=8&compare_id=9')
    const changed = changeFilters(params, { provider_id: '9' })
    expect(changed.has('compare_id')).toBe(false)
    expect(changed.has('page')).toBe(false)
    expect(changed.get('issue')).toBe('silence')
    expect(changeFilters(params, { days: '7' }).has('date')).toBe(false)
    const channel = changeFilters(params, { tab: 'channels' })
    expect(channel.get('days')).toBe('7')
    expect(channel.has('provider_id')).toBe(false)
    expect(analyticsTab(new URLSearchParams('channel_id=123'))).toBe('channels')
    expect(runLocation(4, { channel_id: '8' })).toBe('/changelog?run_id=4&channel_id=8')
    const html = renderToStaticMarkup(<MemoryRouter initialEntries={['/stats?' + params]}><StatsDashboard /></MemoryRouter>)
    expect(html).toContain('Provider performance')
    expect(html).toContain('Loading provider measurements')
  })

  it('links only retained provider outcomes to the same run and selected category', () => {
    const params = new URLSearchParams('provider_id=8&compare_id=9&issue=silence')
    const html = renderToStaticMarkup(<MemoryRouter><ProviderReport report={report} params={params} /></MemoryRouter>)
    expect(html).toContain('Sample (#8)')
    expect(html).toContain('Sample (#9)')
    expect(html).toContain('7 days')
    expect(html).toContain('30 days')
    expect(html).toContain('2 rows excluded')
    expect(html).toContain('href="/changelog?run_id=3&amp;provider_id=8&amp;category=silence"')
    expect(html).not.toContain('href="/changelog?run_id=2')
    expect(html).toContain('Summary only')
    expect(html).toContain('— / 0')
    expect(html).toContain('0 / 1')
  })

  it('shows missing days as gaps and lets a measured zero open its day', () => {
    const series = providerSeries(provider, report.from_day, 7, 'freeze')
    expect(series.map(point => point.value)).toEqual([null, null, 0, null, null, null, null])
    const html = renderToStaticMarkup(<DailyChart series={series} metric="freeze" maximum={1} selected={date} />)
    expect(html.match(/ disabled=""/g)).toHaveLength(6)
    expect(html).toContain('aria-label="2026-01-03 · Frozen picture · 0" aria-pressed="true"')
  })

  it('searches by name or ID, limits large option lists and preserves the selected channel', () => {
    const all = Array.from({ length: 3000 }, (_, i) => ({ id: i + 1, name: 'Sports ' + (i + 1) }))
    expect(matchingChannels(all, ' SPORTS ', '200').visible).toHaveLength(101)
    expect(matchingChannels(all, '#3000', '200').visible.map(c => c.id)).toEqual([200, 3000])
    expect(matchingChannels(all, 'missing', '200').total).toBe(0)
    const html = renderToStaticMarkup(<ChannelAnalytics channels={{ data: all }} selected="200"
      history={{ failed: true }} days="7" />)
    expect(html).toContain('Find a channel')
    expect(html).toContain('Could not load channel #200 for the last 7 days')
    expect(html).toContain('Try again')
  })

  it('keeps historical and skipped observations out of verified counts', () => {
    const first = { timestamp: '2026-01-01T04:30:00Z', available_streams: 2, dead_streams: 1, run_id: 10 }
    const rows = [first, { ...first, run_id: 11, timestamp: '2026-01-04T04:30:00Z', classified: true },
      { ...first, run_id: 12, timestamp: '2026-01-05T04:30:00Z', available_streams: 0, dead_streams: 0, classified: true }]
    const points = channelPoints(rows)
    expect(points[0]).toMatchObject({ working: null, failed: null, historic: 2 })
    expect(points[1].run_id).toBeUndefined()
    expect(points[2]).toMatchObject({ working: 2, failed: 1, historic: null })
    expect(points[3]).toMatchObject({ working: null, failed: null })
    const html = renderToStaticMarkup(<MemoryRouter><ChannelAnalytics channels={{ data: [{ id: 1, name: 'One' }] }}
      history={{ data: rows }} selected="1" days="7" /></MemoryRouter>)
    expect(html).toContain('Incomplete series')
    expect(html).toContain('Channel details')
    expect(html).toContain('/changelog?run_id=11&amp;channel_id=1')
  })
})
