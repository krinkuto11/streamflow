import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { WatcherLimitWarning } from './ShadowBlankMonitor.jsx'

const active = {
  enabled: true,
  running: true,
  max_concurrent_watchers: 1,
  watched_count: 1,
  watcher_limit_skipped_count: 1,
  watcher_limit_skipped_channels: [{ channel_name: 'Sports HD' }],
}
const render = status => renderToStaticMarkup(<WatcherLimitWarning status={status} />)

describe('Watcher limit reached', () => {
  it('appears only for skipped channels, never just a full monitor or a scope exclusion', () => {
    expect(render(null)).toBe('')
    expect(render({ enabled: true, running: true, excluded_active_count: 1 })).toBe('')
    expect(render({ ...active, watcher_limit_skipped_count: 0, excluded_active_count: 1 })).toBe('')
    expect(render({ ...active, enabled: false })).toBe('')
    expect(render({ ...active, running: false })).toBe('')
    expect(render({ ...active, configuration_required: true })).toBe('')
    expect(render({ ...active, max_concurrent_watchers: undefined })).toBe('')
  })

  it('announces the saved limit and links to the field even during a dry run', () => {
    const html = render({ ...active, dry_run: true })
    expect(html).toContain('role="alert"')
    expect(html).toContain('skipped 1 eligible channel at the saved limit of 1')
    expect(html).toContain('Sports HD')
    expect(html).toContain('href="#max_concurrent_watchers"')
  })

  it('masks addresses, bounds the preview and offers an alternative at the maximum', () => {
    const html = render({
      ...active,
      max_concurrent_watchers: 10,
      watcher_limit_skipped_count: 4,
      watcher_limit_skipped_channels: [
        { channel_name: 'Feed https://example.test/secret' },
        { channel_ref: 'channel-456' },
        { channel_name: 'Sports' },
        { channel_name: 'Fourth' },
      ],
    })
    expect(html).toContain('skipped 4 eligible channels at the saved limit of 10')
    expect(html).toContain('[hidden endpoint]')
    expect(html).toContain('channel-456')
    expect(html).toContain('and 1 more')
    expect(html).not.toMatch(/secret|Fourth|increase/i)
    expect(html).toContain('Monitor Scope')
  })
})
