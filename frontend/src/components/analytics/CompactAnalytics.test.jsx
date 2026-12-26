import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { CheckCards, StreamCards } from './MeasurementCards.jsx'
import { ChannelAnalytics } from './ChannelAnalytics.jsx'
import { ProviderReport } from './ProviderAnalytics.jsx'
import { RecommendationList } from './Recommendations.jsx'

vi.mock('@/hooks/use-compact-view.js', () => ({ useCompactView: () => true }))

const render = children => renderToStaticMarkup(<MemoryRouter>{children}</MemoryRouter>)
const date = '2026-01-03'
const totals = {
  success_rate: 0, measured: 1, working: 0, failed: 1, unchecked: 2, quality: 0, measured_days: 1,
  avg_wait_s: 0.1, wait_samples: 1, retries: 0, retry_samples: 1, silence: 1, silence_samples: 1,
  blank: null, blank_samples: 0, freeze: 0, freeze_samples: 1,
}
const provider = { name: 'Same', id: 8, periods: { 7: totals, 30: { ...totals, silence: 3 } }, trend: [{ day: date, ...totals }] }
const report = {
  providers: [provider, { ...provider, id: 9 }], from_day: '2026-01-01', to_day: '2026-01-30', days: 30,
  observed_days: 1, unassigned: 2, page: 1, page_size: 30, matches: 2,
  runs: [{ run_id: 3, provider_id: 8, retained: true, day: date, ...totals },
    { run_id: 2, provider_id: 9, retained: false, day: date, ...totals }],
}

describe('Compact analytics views', () => {
  it('uses the selected window and account IDs and keeps scoped retained links outside details', () => {
    const params = new URLSearchParams('days=30&provider_id=8&compare_id=9&issue=silence&date=' + date)
    const html = render(<ProviderReport report={report} params={params} />)
    const cards = html.split('<article').slice(1)
    expect(cards).toHaveLength(4)
    expect(cards[0]).toContain('Same (#8)')
    expect(cards[1]).toContain('Same (#9)')
    expect(cards[0].split('<details')[0]).toContain(' · 3')
    expect(cards[0]).toContain('30 days · 0/1 working · 1 failed · 0 quality issues · 2 unverified')
    expect(cards[0]).toContain('aria-pressed="true"')
    expect(cards[2].split('<details')[0]).toContain('/changelog?run_id=3&amp;provider_id=8&amp;category=silence')
    expect(cards[2]).toContain('0% success')
    expect(cards[2]).toContain('— / 0')
    expect(cards[3]).toContain('Summary only')
    expect(cards[3]).not.toContain('href="/changelog?run_id=2')
  })

  it('preserves newest-first history and never promotes historical rows to verified', () => {
    const first = { timestamp: date, available_streams: 2, dead_streams: 1, run_id: 10, timeLabel: 'Jan 3' }
    const rows = [first, { ...first, run_id: 11, classified: true, timeLabel: 'Jan 4' }]
    const html = render(<ChannelAnalytics channels={{ data: [{ id: 1, name: 'One' }] }}
      history={{ data: rows }} selected="1" days="7" />)
    const cards = html.split('<article').slice(1)
    expect(cards).toHaveLength(2)
    expect(cards[0]).toContain('Verified counts')
    expect(cards[0]).toContain('2 working · 1 failed')
    expect(cards[0].split('<details')[0]).toContain('Channel details')
    expect(cards[0]).toContain('/changelog?run_id=11&amp;channel_id=1')
    expect(cards[1]).toContain('Earlier or incomplete report')
    expect(cards[1]).not.toContain('2 working')
  })

  it('limits the initial check list and distinguishes missing from measured zero', () => {
    const checks = Array.from({ length: 11 }, (_, i) => ({ id: i + 1, timeLabel: 'Day ' + i,
      run_type: 'automation_run', total_streams: 10, global_dead_count: i === 9 ? null : 0 }))
    const html = render(<CheckCards rows={checks} />)
    expect(html.match(/<article/g)).toHaveLength(10)
    expect(html.indexOf('Open run #11')).toBeLessThan(html.indexOf('Open run #10'))
    expect(html).toContain('Show older checks')
    expect(html).toContain('No failure count')
    expect(html).toContain('0 failed')
    expect(html).not.toContain('undefined')
  })

  it('only offers account selection for real IDs and retains score and resolution counts', () => {
    const row = { provider_id: 7, provider_name: 'Same (#7)', total_streams: 3, dead_streams: 1,
      avg_bitrate_kbps: 3000, avg_quality_score: 9, res_2160p: 1 }
    const html = render(<StreamCards rows={[row, { ...row, provider_id: null, provider_name: 'Unknown' }]} />)
    expect(html.match(/Select account #/g)).toHaveLength(1)
    expect(html).toContain('Select account #7')
    expect(html).toContain('Average quality score 9')
    expect(html).toContain('2160p</dt><dd>1')
  })

  it('keeps recommendations read-only and links directly to the setting', () => {
    const item = { kind: 'failed', status: 'insufficient', threshold: '20 samples', sample: 'Insufficient reports', examples: [] }
    const html = render(<RecommendationList data={{ items: [item], checks: 0, full_checks: 0 }} />)
    expect(html.split('<details')[0]).toContain('Insufficient reports')
    expect(html.split('<details')[0]).toContain('/settings#profiles/provider-overrides-title')
    expect(html).toContain('20 samples')
    expect(html).not.toContain('Apply')
  })
})
