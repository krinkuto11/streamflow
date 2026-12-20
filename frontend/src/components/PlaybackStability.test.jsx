import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { PlaybackStabilityHistory, PlaybackStabilityScoring, sortHistory } from './PlaybackStability.jsx'

const source = { stream_name: 'Sports HD', observed_seconds: 600, stalled_seconds: 0, failovers: 0 }

describe('Playback Stability controls and evidence', () => {
  it('keeps profile scoring off by default and gates it on saved recording settings', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityScoring weights={{}} onChange={() => {}} recordingEnabled={false} />)
    expect(html).toContain('data-state="unchecked"')
    expect(html).toContain('disabled=""')
    expect(html).toContain('Enable Record Playback Stability in Settings')
    expect(html).toContain('0.15 limits the deduction to 15%')
  })
  it('preserves an enabled profile setting when recording is temporarily disabled', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityScoring weights={{ use_playback_stability: true }} onChange={() => {}} recordingEnabled={false} />)
    expect(html).toContain('data-state="checked"')
    expect(html).toContain('disabled=""')
  })
  it('does not silently enable profile scoring when recording is enabled', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityScoring weights={{}} onChange={() => {}} recordingEnabled />)
    expect(html).toContain('data-state="unchecked"')
    expect(html).toContain('Streams without sufficient history keep their existing quality score')
  })
  it('reports settings failures instead of presenting failed loads as disabled settings', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityScoring weights={{}} onChange={() => {}} recordingEnabled={false} loadError />)
    expect(html).toContain('Recording settings could not load')
    expect(html).toContain('disabled=""')
  })
  it('distinguishes identically named sources by provider next to the stream name', () => {
    const streams = [
      { ...source, stream_id: 1, provider_id: 3, provider_name: 'North' },
      { ...source, stream_id: 2, provider_id: 7, provider_name: 'South', observed_seconds: 1200 },
    ]
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, streams }} />)
    expect([...html.matchAll(/<th [^>]*><button[^>]*>([^<]+)/g)].map(match => match[1])).toEqual([
      'Stream source', 'Provider', 'Last start', 'Observed', 'Stalled', 'Failovers', 'Stability',
    ])
    const rows = html.split('<tbody>')[1].split('</tr>')
    expect(rows[0]).toMatch(/Sports HD<\/td><td[^>]*>North \(3\)<\/td>/)
    expect(rows[0]).toContain('<td>10 min</td>')
    expect(rows[1]).toMatch(/Sports HD<\/td><td[^>]*>South \(7\)<\/td>/)
    expect(rows[1]).toContain('<td>20 min</td>')
  })
  it('shows the session start in local time independently of when the source was last seen', () => {
    const start = new Date('2026-12-19T23:59:45.125Z')
    const streams = [{ ...source, stream_id: 1, started_at: start.getTime() / 1000, last_seen: start.getTime() / 1000 + 600 }]
    const view = { page: 1, sort: 'started_at', order: 'desc', search: '' }
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, streams }} view={view} />)
    expect(html).toMatch(/aria-sort="descending"><button[^>]*>Last start/)
    expect(html).toMatch(/<time [^>]*datetime="2026-12-19T23:59:45\.125Z"/i)
    expect(html).toContain(start.toLocaleDateString())
    expect(html).toContain(start.toLocaleTimeString())
    expect(html).toContain('your local time')
  })
  it('leaves old records and invalid timestamps unavailable without substituting last_seen', () => {
    const streams = [undefined, null, 0, -1, 'invalid', Infinity, 1e15].map((started_at, i) => ({
      ...source, stream_id: i + 1, started_at, last_seen: 1797720000,
    }))
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, streams }} />)
    expect(html.match(/>Unavailable<\/span>/g)).toHaveLength(streams.length)
    expect(html).not.toContain('<time ')
    expect(html).not.toContain('Invalid Date')
  })
  it('sorts from page one without losing the search and toggles only the active column', () => {
    const view = { page: 4, sort: 'recent', order: 'desc', search: 'North' }
    for (const [key, order] of Object.entries({
      stream_name: 'asc', provider: 'asc', started_at: 'desc', observed_seconds: 'desc',
      stalled_seconds: 'desc', failovers: 'desc', score: 'asc',
    })) {
      const sorted = sortHistory(view, key)
      expect(sorted).toEqual({ page: 1, sort: key, order, search: 'North' })
      expect(sortHistory(sorted, key).order).toBe(order === 'asc' ? 'desc' : 'asc')
    }
    expect(view.page).toBe(4)
  })
  it('announces the filtered range, sort direction and final page', () => {
    const status = { enabled: true, streams: [{ ...source, stream_id: 1 }], page: 5, page_size: 50,
      total_streams: 230, matched_streams: 201 }
    const view = { search: 'Sports', sort: 'score', order: 'asc', page: 5 }
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={status} view={view} />)
    expect(html).toContain('201–201 of 201 sources · 230 total')
    expect(html).toContain('Page 5 of 5')
    expect(html).toContain('aria-label="Search by stream source, provider name or ID"')
    expect(html).toContain('value="Sports"')
    expect(html).toMatch(/aria-label="Next page"[^>]*disabled/)
    expect(html.match(/aria-sort=/g)).toHaveLength(1)
    expect(html).toMatch(/aria-sort="ascending"><button[^>]*>Stability/)
  })
  it('keeps the search and reset controls available for empty results', () => {
    const status = { enabled: true, streams: [], total_streams: 4, matched_streams: 0 }
    const view = { search: 'absent', sort: 'recent', order: 'desc', page: 1 }
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={status} view={view} />)
    expect(html).toContain('No matching sources')
    expect(html).toContain('Reset view')
    expect(html).toContain('value="absent"')
    expect(html).not.toContain('No playback history yet')
    expect(html).not.toContain('<table')
  })
  it('shows an unknown account by ID and a dash when the provider ID is unavailable', () => {
    const streams = [
      { ...source, stream_id: 1, provider_id: 5, provider_name: null },
      { ...source, stream_id: 2, provider_id: null, provider_name: null },
      { ...source, stream_id: 3 },
    ]
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, streams }} />)
    expect(html).toContain('Unknown (5)')
    expect(html.match(/>—<\/td>/g)).toHaveLength(2)
  })
  it('masks network addresses in provider names while displaying the account ID', () => {
    const streams = [{ ...source, stream_id: 1, provider_id: 3, provider_name: 'https://example.test/private' }]
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, streams }} />)
    expect(html).toContain('[hidden endpoint] (3)')
    expect(html).not.toContain('example.test')
  })
  it('never shows an unobserved source as zero percent stability', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, recording: true, active_playbacks: 1,
      streams: [{ stream_id: 1, stream_name: 'Sample', observed_seconds: 60, stalled_seconds: 0, failovers: 0, score: null, eligible: false }] }} />)
    expect(html).toContain('Not enough data')
    expect(html).not.toContain('0%')
    expect(html).toContain('Sample')
  })
  it('shows measured zero percent distinctly from missing data', () => {
    const html = renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, recording: true, active_playbacks: 1,
      streams: [{ stream_id: 1, observed_seconds: 600, stalled_seconds: 600, failovers: 1, score: 0, eligible: true }] }} />)
    expect(html).toContain('0%')
    expect(html).not.toContain('Not enough data')
  })
  it('shows disabled collection and unavailable playback data clearly', () => {
    expect(renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: false }} />)).toContain('Recording is off')
    expect(renderToStaticMarkup(<PlaybackStabilityHistory status={{ enabled: true, error: 'Playback data unavailable', streams: [] }} />)).toContain('role="alert"')
  })
})
