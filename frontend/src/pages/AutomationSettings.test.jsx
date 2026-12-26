import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import AutomationSettings from './AutomationSettings.jsx'
import { ConnectionCheck, SaveFeedback } from '@/components/Automation/SettingsFeedback.jsx'

vi.mock('@/hooks/use-settings-draft.js', () => ({
  useSettingsDraft: () => ({
    draft: { automation: {}, scheduling: {}, connection: {}, openstream: {}, monitoring: {}, playback: {} },
    tests: { connection: {}, openstream: {} },
    changes: [{ section: 'automation', field: 'maintenance_window_enabled' }],
    dirty: ['automation'], errors: [], unavailable: [], loading: false, saving: false,
  }),
}))

function render(hash) {
  return renderToStaticMarkup(<MemoryRouter initialEntries={['/settings#' + hash]}>
    <AutomationSettings />
  </MemoryRouter>)
}

describe('Settings', () => {
  it('exposes the Dispatcharr and OpenStream forms on the existing connection link', () => {
    const html = render('connection')
    expect(html).toContain('Dispatcharr Connection')
    expect(html).toContain('Test Connection to OpenStream')
    expect(html).toContain('Advanced stream fetch settings')
    expect(html).not.toContain('Automation Run Policy')
  })
  it('opens the actual maintenance control and renders one common save bar', () => {
    const html = render('maintenance-window-enabled')
    expect(html).toContain('id="maintenance-window-enabled"')
    expect(html).toContain('Review Changes')
    expect(html.match(/Save Changes/g)).toHaveLength(1)
    expect(html).not.toContain('EPG refresh interval')
  })
  it('keeps global refresh intervals separate from EPG event scheduling', () => {
    const html = render('general')
    expect(html).toContain('id="udi-refresh-interval"')
    expect(html).toContain('href="/scheduling"')
    expect(html).not.toContain('Run all due periods')
  })
  it('renders tested and saved states independently and explains pending changes', () => {
    const html = renderToStaticMarkup(<ConnectionCheck label="Dispatcharr" config={{}} test={{ stale: true }} changed />)
    expect(html).toContain('Test again')
    expect(html).toContain('Unsaved changes')
    expect(html).not.toContain('successful')
    const partial = renderToStaticMarkup(<SaveFeedback feedback={{ saved: ['automation'], failed: ['monitoring'], refreshFailed: [] }} />)
    expect(partial).toContain('Saved Run Policy')
    expect(partial).toContain('Could not save Monitoring')
  })
})
