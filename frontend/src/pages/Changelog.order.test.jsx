import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { ChangelogEntry } from './Changelog.jsx'

// Expose the nested channel tables during server rendering.
vi.mock('@/components/ui/accordion.jsx', async importOriginal => ({
  ...await importOriginal(),
  AccordionContent: ({ children }) => children,
}))

describe('recorded channel order', () => {
  it.each(['single_channel_check', 'batch_stream_check'])(
    'preserves profile priority, unscored rows and ties in %s',
    action => {
      const streams = Object.freeze([
        { stream_id: 8, stream_name: 'Feed A', score: 0.6 },
        { stream_id: 5, stream_name: 'Feed B' },
        { stream_id: 3, stream_name: 'Feed C', score: 0.9 },
        { stream_id: 9, stream_name: 'Feed D', score: 0, status: 'dead', quality_reason_detail: 'revival_disabled' },
        { stream_id: 2, stream_name: 'Feed E', score: 0, status: 'blank', quality_reason_detail: 'blank_detected' },
      ])
      const entry = {
        action, timestamp: '2026-12-20T16:16:00Z', details: { channel_id: 8 },
        subentries: [{ group: 'check', items: [{
          channel_id: 8, channel_name: 'Sports',
          stats: { total_streams: streams.length, stream_details: streams },
        }] }],
      }
      const html = renderToStaticMarkup(<ChangelogEntry entry={entry} />)
      expect(html.match(/Feed [A-E]/g)).toEqual(streams.map(stream => stream.stream_name))
      expect(html).toContain('Automatic revival disabled')
      expect(html).toContain('Blank video detected')
    },
  )
})
