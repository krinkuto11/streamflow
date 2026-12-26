import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { ChangelogPreflightStreams } from '@/components/ChangelogPreflightSummary.jsx'
import { RunCheckTimings } from '@/components/RunCheckTimings.jsx'
import { ComparisonResults } from '@/components/changelog/RunComparison.jsx'
import { ChangelogEntry, StepContent } from './Changelog.jsx'

vi.mock('@/hooks/use-compact-view.js', () => ({ useCompactView: () => true }))
// Include channels inside a closed Radix accordion when testing their static markup.
vi.mock('@/components/ui/accordion.jsx', async original => ({
  ...await original(), AccordionContent: ({ children }) => children,
}))

const endpoint = 'https://example.invalid/SECRET'
const entry = { id: 17, timestamp: '2026-12-24T11:00:00Z', job_outcome: 'completed_degraded' }
const streams = Object.freeze([
  { stream_id: 8, stream_name: 'Feed A', m3u_account: endpoint, status: 'completed', score: 0.6,
    video_codec: 'h264', audio_codec: 'aac', fps: 25, resolution: '1920x1080', bitrate: '2560 kbps' },
  { stream_id: 1, stream_name: 'Feed B', status: 'completed', from_cache: true, skip_reason: 'adaptive_interval' },
  { stream_id: 3, stream_name: 'Feed C', status: 'dead', score: 0, quality_reason_detail: 'revival_disabled' },
])

describe('compact activity results', () => {
  it.each(['single_channel_check', 'batch_stream_check'])('keeps one ordered result list and accessible actions in %s', action => {
    const data = { ...entry, action, details: { program_name: endpoint, dead_streams: 1 }, subentries: [
      { group: 'check', items: [{ channel_id: 3, channel_name: 'Test channel', stats: { stream_details: streams } }] },
    ] }
    const html = renderToStaticMarkup(<ChangelogEntry entry={data} onExport={vi.fn()} onCompare={vi.fn()} />)
    expect(html.match(/Feed [A-C]/g)).toEqual(['Feed A', 'Feed B', 'Feed C'])
    expect(html).not.toContain('<table')
    expect(html).not.toContain('SECRET')
    expect(html.match(/aria-haspopup="dialog"/g)).toHaveLength(1)
    for (const text of ['Completed with issues', 'Run details', 'Stream details', 'Automatic revival disabled',
      'Stable source · adaptive interval', 'Cached', '1920x1080', 'h264 / aac', '2560 kbps', '0.60', '0.00',
      'Export full run', 'Export dead, blank, freeze, and failed streams', 'Filter results']) {
      expect(html).toContain(text)
    }
    expect(html.indexOf('Export full run')).toBeLessThan(html.indexOf('Run details'))
    expect(html.indexOf('Filter results')).toBeLessThan(html.indexOf('Run details'))
  })

  it('keeps the channel link, native disclosure button and progress of an export', () => {
    const data = { ...entry, action: 'automation_run', details: { periods: [
      { period_name: endpoint, channels: [{ channel_id: 5, channel_name: 'News', profile_name: endpoint, steps: [
        { step: 'Quality Check', status: 'success', details: { checked_streams: streams } },
      ] }] },
    ] } }
    const html = renderToStaticMarkup(<ChangelogEntry entry={data} onExport={vi.fn()} exportingScope="dead" onCompare={vi.fn()} />)
    expect(html).toContain('Compare check')
    expect(html).toContain('Exporting run #17')
    expect(html).toContain('aria-busy="true"')
    expect(html).toMatch(/<button[^>]+aria-expanded="false"[^>]*><span[^>]*>.*?Quality Check/)
    expect(html).toContain('aria-haspopup="dialog"')
    expect(html).not.toContain('SECRET')
    expect(html).toContain('News')
  })

  it('keeps incomplete visual checks distinct from a pass, plus audio and account timing evidence', () => {
    const details = { checked_streams: [{
      ...streams[0], visual_probe_ran: true, visual_probe_incomplete: true, visual_probe_incomplete_reason: 'timeout',
      freeze_probe_ran: true, freeze_detected: false, silent_audio_detected: true, silent_audio_confirmed: true,
      provider_check: { mode: 'basic', duration_s: 8, wait_s: 12 }, audio_health: { reason: 'window_too_short' },
    }] }
    const html = renderToStaticMarkup(<StepContent step={{ step: 'Quality Check', status: 'success', details }} />)
    for (const label of ['Incomplete measurement', 'Probe timed out', 'Inconclusive', 'Confirmed silent audio',
      'Sample too short', 'Capacity wait', '12s', '8s target']) expect(html).toContain(label)
    expect(html).not.toContain('Not detected')
    expect(html).not.toContain('<table')
    expect(html).not.toContain('SECRET')
  })

  it('preserves previous measurement time and distinguishes reused results from fresh checks', () => {
    const html = renderToStaticMarkup(<ChangelogPreflightStreams rows={[
      { ...streams[0], measurement: 'reused', measurement_checked_at: entry.timestamp },
    ]} />)
    for (const label of ['Known good reused', 'Passed previously', 'Measurement details', 'Previous successful check:',
      '1920x1080', '2560 kbps']) expect(html).toContain(label)
    expect(html).not.toContain('Freshly checked')
    expect(html).not.toContain('<table')
    expect(html).not.toContain('SECRET')
  })

  it('shows phase and account distributions without a wide table', () => {
    const stats = { count: 6, median: 1, p95: 4, max: 8 }
    const html = renderToStaticMarkup(<RunCheckTimings timings={{
      phases: { wait_s: stats }, wait_by_account: { 3: stats }, wait_reasons_s: { active_viewers: 5 },
    }} />)
    expect(html).not.toContain('<table')
    for (const label of ['Waiting for capacity', 'Timing details', 'P95 4.00 s', 'Active viewers',
      'Provider #3 wait', '6 samples', 'Median', '1.00 s', 'Max', '8.00 s']) expect(html).toContain(label)
  })
})

describe('compact saved comparisons', () => {
  it('keeps the names interactive once and exposes earlier-only results without claiming recovery', () => {
    const source = { channel: 'News', stream: 'Source one', run_id: 16, outcomes: ['working'], unverified: [], rank: 2,
      rank_source: 'selection', provider: endpoint, profile: endpoint }
    const item = { stream_id: 5, channel_id: 8, change: 'missing', run_id: 17, baseline_id: 16, previous: source }
    const data = { matches: 2, items: [item, { ...item, stream_id: 6, change: 'new', current: {
      ...source, stream: 'Source two', run_id: 17, rank: 1, outcomes: ['blank'], reason: 'blank_detected',
    } }], page_size: 50, page: 1, run_count: 1, compared: 1, counts: { missing: 1, new: 1 } }
    const html = renderToStaticMarkup(<ComparisonResults data={data} query={{ scope: 'range' }} />)
    expect(html.match(/aria-haspopup="dialog"/g)).toHaveLength(2)
    expect(html.match(/<article /g)).toHaveLength(2)
    expect(html).not.toContain('SECRET')
    expect(html.indexOf('Open check #17')).toBeLessThan(html.indexOf('Compare measurements'))
    for (const label of ['No recorded assignment in the current check', 'Current #17 · No recorded assignment',
      'Blank video detected', 'Earlier #16', 'Selected #2', 'Selected #1', 'Source two', 'News']) {
      expect(html).toContain(label)
    }
  })
})
