import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { ChannelView, Sample } from './ChannelDetails.jsx'
import { ChannelDetailsLink } from './ChannelDetailsLink.jsx'

const first = { run_id: 77, timestamp: '2026-02-06T15:40:00Z', channel: 'Old name', events: [],
  results: [{ outcomes: ['quality', 'blank'], stream_id: 12, unverified: ['silence'] }] }
const current = { name: 'New name', profile: 'Day', profile_id: 42, streams: [{ id: 12 }] }
const view = (data, path = '/') => renderToStaticMarkup(
  <MemoryRouter initialEntries={[path]}><ChannelView data={data} /></MemoryRouter>)

describe('Channel details', () => {
  it('pins an older report without labelling historical results as current', () => {
    const next = { ...first, run_id: 81, results: [] }
    const html = view({ channel_id: 8, selected: 77, current, history: [next, first] })
    expect(html).toContain('New name')
    expect(html).toContain('Saved under a different name')
    expect(html).toContain('Old name')
    expect(html).toContain('Day (#42)')
    expect(html).toContain('href="/changelog?run_id=77&amp;channel_id=8"')
    expect(html).not.toContain('View run #81')
    expect(html).toContain('Quality issues')
    for (const name of ['Overview', 'Streams', 'Quality history', 'Matching', 'Logs']) expect(html).toContain(name)
  })

  it('keeps filters for the selected run and resets pagination for the narrower channel scope', () => {
    const data = { channel_id: 8, selected: 77, history: [first] }
    const dashboard = view(data, '/?result_run=77&result_filter=quality&result_page=3')
    expect(dashboard).toContain('channel_id=8&amp;category=quality"')
    const path = '/changelog?run_id=77&baseline_id=62&provider_id=10&change=new&result_page=4'
    expect(view(data, path)).toContain('channel_id=8&amp;provider_id=10&amp;change=new&amp;baseline_id=62"')
    expect(view(data, path.replace('77', '22'))).not.toContain('baseline_id')
  })

  it('allows missing inventory and makes unavailable reports visible', () => {
    const html = view({ channel_id: 8, history: [], unreadable: [99] })
    expect(html).toContain('No current inventory')
    expect(html).toContain('No saved checks')
    expect(html).toContain('Incomplete reports')
    expect(html).not.toContain('View run')
  })

  it('distinguishes report positions from verified ranks and omits skipped measurements', () => {
    const sample = { ...first.results[0], rank: 2, resolution: '1080p' }
    const render = extra => renderToStaticMarkup(<Sample row={{ ...sample, ...extra }} />)
    const skipped = render({ measured: false, rank_source: 'report' })
    expect(skipped).toContain('Report position 2')
    expect(skipped).toContain('Not verified · Silence')
    expect(skipped).not.toContain('1080p')
    const measured = render({ measured: true, rank_source: 'selection' })
    expect(measured).toContain('Rank 2')
    expect(measured).toContain('1080p')
  })

  it('provides a keyboard-accessible dialog trigger only for valid channel ids', () => {
    const render = id => renderToStaticMarkup(<ChannelDetailsLink channelId={id}>Channel X</ChannelDetailsLink>)
    expect(render(18)).toContain('aria-haspopup="dialog"')
    for (const id of [-1, null, 'unknown', 0]) expect(render(id)).toBe('Channel X')
  })
})
