import { describe, it, expect } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { HealthResults, supportPreview } from './SystemHealth.jsx'

const report = {
  checked_at: '2026-12-26T01:00:00Z', version: '2.11.1', extended: true, extra: 'SECRET',
  checks: [
    { id: 'database', title: 'Database', detail: 'Ready.', status: 'ok' },
    { id: 'hardware', title: 'Decoding', detail: 'Unavailable.', status: 'unknown' },
    { id: 'shadow', title: 'Shadow', detail: 'Review limit.', status: 'warning', target: '/shadow-monitor' },
    { id: 'media_gpu', title: 'GPU', detail: 'Disabled.', status: 'skipped', raw: { error: 'SECRET' } },
  ],
  events: [{ at: '2026-12-26T01:00:00Z', level: 'warning', area: 'stream', message: 'SECRET' }],
}

describe('System Health', () => {
  it('distinguishes unverified and disabled checks from failures and links to settings', () => {
    const html = renderToStaticMarkup(<MemoryRouter><HealthResults report={report} /></MemoryRouter>)
    for (const text of ['1 to review', '1 passed', '2 unverified or skipped', 'href="/shadow-monitor"', 'GPU']) {
      expect(html).toContain(text)
    }
  })
  it('exports only the approved report fields', () => {
    const preview = supportPreview(report)
    expect(preview).not.toContain('SECRET')
    expect(preview).not.toContain('/shadow-monitor')
    expect(JSON.parse(preview).checks).toHaveLength(4)
  })
})
