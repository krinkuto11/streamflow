import { renderToStaticMarkup } from 'react-dom/server'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import AutomationProfileEditor from '@/pages/AutomationProfileEditor.jsx'
import { describe, expect, it } from 'vitest'
import AutomationProfileStudio, { ProfileCards } from './AutomationProfileStudio.jsx'
import AutomationPeriods, { PeriodCard } from './AutomationPeriods.jsx'
import { ComparisonCards, PlaylistPriority } from './ProfileTools.jsx'
import { profileComparison } from '@/lib/profile-tools.js'

const base = { name: 'Default', id: 'default', stream_checking: { enabled: false } }
const named = { name: 'Evening', id: '1 / 2', m3u_update: { enabled: true },
  stream_checking: { enabled: true, min_resolution: '1080p', min_bitrate: 5500 } }

describe('Compact automation views', () => {
  it('preserves profile focus targets, actions and protected profiles', () => {
    const html = renderToStaticMarkup(<ProfileCards profiles={[base, named]} selected={[named.id]} />)
    expect(html.match(/<article/g)).toHaveLength(2)
    expect(html.match(/<details/g)).toHaveLength(2)
    expect(html).toContain('id="profile-row-1%20%2F%202" tabindex="-1"')
    expect(html).toContain('Checking on')
    expect(html).toContain('Playlist updates on · Matching off')
    expect(html).toContain('Minimum resolution 1080p · Minimum bitrate 5500 kbps')
    expect(html).toContain('aria-label="Edit Default"')
    expect(html).toContain('aria-label="Duplicate Default"')
    expect(html).not.toContain('aria-label="Delete Default"')
    expect(html).not.toContain('aria-label="Select Default')
    expect(html).toContain('aria-label="Delete Evening"')
    expect(html).toContain('aria-label="Select Evening for bulk deletion"')
    expect(html).toContain('aria-checked="true"')
  })

  it('labels both values in saved order and distinguishes missing from off', () => {
    const rows = profileComparison(base, named, false)
    const html = renderToStaticMarkup(<ComparisonCards rows={rows} first={base} second={named} />)
    expect(html.match(/<article/g)).toHaveLength(rows.length)
    expect(html).toContain('Default (#default)')
    expect(html).toContain('Evening (#1 / 2)')
    expect(html).toContain('Not set → On')
    expect(html).toContain('Off → On')
    expect(html).toContain('Profile values')
  })

  it('keeps schedule actions above details and shows disabled periods with assignments and the last skip', () => {
    const period = { name: 'Night', id: '3', channel_count: 7, enabled: false, schedule: { type: 'cron', value: '0 2 * * *' },
      priority: 2, catch_up_missed_runs: true, missed_run_grace_minutes: 10, last_skip: { message: 'Already running' } }
    const render = changes => renderToStaticMarkup(<PeriodCard period={{ ...period, ...changes }} />)
    const html = render()
    expect(html).toContain('Disabled')
    expect(html).toContain('Cron: 0 2 * * * · 7 channels')
    expect(html).toContain('Last skip · Already running')
    expect(html.split('<details')[0]).toContain('aria-label="Delete Night"')
    expect(html.split('<details')[0]).toContain('aria-label="Edit Night"')
    expect(html).toContain('Startup catch-up on')
    expect(html).toContain('Missed-run grace 10 min')
    expect(render({ enabled: true, channel_count: 0 })).toContain('No assigned channels')
    expect(render({ enabled: true })).toContain('Enabled')
  })

  it('shows priority by account ID, masks addresses and labels both reorder controls', () => {
    const accounts = [{ id: 1, name: 'Same' }, { id: 2, name: 'Same' }, { id: 3, name: '10.0.0.1' }]
    const render = enabled => renderToStaticMarkup(<PlaylistPriority accounts={accounts} order={[2, 4, 2, 1]} enabled={enabled} />)
    const html = render(true)
    expect(html.match(/<li/g)).toHaveLength(3)
    expect(html.indexOf('ID 2')).toBeLessThan(html.indexOf('ID 1'))
    expect(html).not.toContain('10.0.0.1')
    expect(html).not.toContain('ID 4')
    expect(html).toContain('aria-label="Move account #2 up"')
    expect(html).toContain('aria-label="Move account #1 down"')
    expect(html.match(/disabled=""/g)).toHaveLength(2)
    expect(render(false).match(/disabled=""/g)).toHaveLength(6)
  })

  it('announces loading without displaying empty states or initial defaults', () => {
    const router = createMemoryRouter([{ path: '/', element: <>
      <AutomationProfileStudio /><AutomationPeriods /><AutomationProfileEditor />
    </> }])
    const html = renderToStaticMarkup(<RouterProvider router={router} />)
    expect(html).toContain('Loading profile…')
    expect(html).toContain('Loading profiles…')
    expect(html).toContain('Loading periods…')
    expect(html).not.toContain('No automation')
    expect(html).not.toContain('Enable Regular Automation')
  })
})
