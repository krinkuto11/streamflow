import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { ChangelogEntry, StepContent } from './Changelog.jsx'

const entry = (details = {}, stats = {}) => ({
  timestamp: '2026-11-04T20:00:00Z', action: 'single_channel_check',
  details: { channel_id: 8, channel_name: 'Sports <1>', program_name: 'Team A vs Team B', ...details },
  subentries: [{ group: 'check', items: [{ channel_id: 8, channel_name: 'Legacy channel', stats: {
    total_streams: 1, stream_details: [{ stream_id: 1, stream_name: 'Feed 1', score: 1 }], ...stats,
  } }] }],
})

describe('automation quality results', () => {
  const quality = details => renderToStaticMarkup(
    <StepContent step={{ step: 'Quality Check', status: 'success', details }} />
  )

  it('distinguishes protected viewers, grace and deferred probes with and without a cached score', () => {
    const html = quality({
      skipped_streams_count: 4,
      skipped_streams: [
        { id: 1, name: 'Playing', skip_reason: 'active_viewer_protected' },
        { id: 2, name: 'Recent', skip_reason: 'grace_period' },
        { id: 3, name: 'Busy', skip_reason: 'shadow_watcher_capacity',
          provider_check: { mode: 'basic', duration_s: 8, wait_s: 15 } },
      ],
      checked_streams: [{ stream_id: 4, stream_name: 'Saved score', provider_limit_skipped: true,
        from_cache: true, reason_detail: 'provider_capacity', status: 'completed' }],
    })
    for (const text of ['Skipped Streams (4)', 'Active viewer protection', 'Grace period',
      'Shadow watcher using provider capacity', 'Capacity wait', '15s', 'Provider capacity unavailable',
      'Stream results (1)', 'Cached']) expect(html).toContain(text)
    expect(html).not.toContain('Analyzed Streams')
    expect(html.match(/>Saved score</g)).toHaveLength(2)
  })

  it('explains an early provider limit with no per-stream details', () => {
    const html = quality({ skipped_streams_count: 2, skip_reason: 'max_streams_reached' })
    expect(html).toContain('Skipped Streams (2)')
    expect(html).toContain('Provider stream limit reached')
    expect(html).not.toContain('Grace')
  })

  it('uses the measured count even when all ranked streams came from cache', () => {
    const run = { action: 'automation_run', timestamp: '2026-11-04T20:00:00Z', details: {
      streams_analyzed: 1, check_timings: { phases: {}, counts: { measured: 0, skipped: 1 } },
    } }
    const html = renderToStaticMarkup(<ChangelogEntry entry={run} />)
    expect(html).toMatch(/Streams Measured<\/p><p[^>]*>0<\/p>/)
    expect(html).not.toContain('Streams Analyzed')
  })

  it('keeps the original heading for fresh checks', () => {
    expect(quality({ checked_streams: [{ stream_id: 1, stream_name: 'Fresh' }] }))
      .toContain('Analyzed Streams (1)')
  })
})

describe('single-channel changelog layout', () => {
  it('shows the channel/event in the heading and exposes the list with one collapsed control', () => {
    const html = renderToStaticMarkup(<ChangelogEntry entry={entry()} />)
    expect(html).toMatch(/<h3[^>]*>Sports &lt;1&gt;<\/h3>/)
    expect(html).toContain('Team A vs Team B')
    expect(html).toContain('Stream results (1)')
    expect(html.match(/aria-expanded="false"/g)).toHaveLength(1)
    expect(html).not.toContain('Single Channel Check Details')
    expect(html).not.toContain('Checked Streams. Checked:')
  })

  it('keeps preflight reuse results and detailed metrics directly accessible without duplicate names', () => {
    const html = renderToStaticMarkup(<ChangelogEntry entry={entry({ run_mode: 'teamarr_preflight' }, {
      preflight_inspection: { streams: [{ stream_id: 1, measurement_source: 'previous_measurement', reason: 'known_good_reused' }] },
    })} />)
    expect(html).toContain('Known good reused: 1')
    expect(html).toContain('Stream results (1)')
    expect(html).toContain('Additional stream metrics (1)')
    expect(html.match(/Sports &lt;1&gt;/g)).toHaveLength(1)
    expect(html.match(/Team A vs Team B/g)).toHaveLength(1)
    expect(html).not.toContain('Single Channel Check Details')
  })

  it('uses historical subentry names when details lack a name and handles absent results', () => {
    const historical = entry({ channel_name: undefined, program_name: undefined })
    expect(renderToStaticMarkup(<ChangelogEntry entry={historical} />)).toMatch(/<h3[^>]*>Legacy channel<\/h3>/)
    historical.subentries = []
    const html = renderToStaticMarkup(<ChangelogEntry entry={historical} />)
    expect(html).toMatch(/<h3[^>]*>Channel 8<\/h3>/)
    expect(html).toContain('No stream results were recorded for this check.')
  })

  it('preserves grouped detail navigation for multi-channel batch runs', () => {
    const batch = { ...entry(), action: 'batch_stream_check' }
    const html = renderToStaticMarkup(<ChangelogEntry entry={batch} />)
    expect(html).toContain('Batch Stream Check Details')
    expect(html).not.toContain('Stream results (1)')
    expect(html).not.toMatch(/<h3[^>]*>Sports/)
  })
})
