import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup as render } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import StreamChecker from '@/pages/StreamChecker.jsx'
import { getProfileSlotMatrixRows } from '@/lib/provider-progress-display.js'
import { CheckerPages, ConfirmClear } from './CheckerActions.jsx'
import { DeadStreamsPanel } from './DeadStreamsPanel.jsx'
import { ProfileCards, ProviderProgress } from './ProviderCards.jsx'
import { StreamProgress } from './StreamProgress.jsx'

vi.mock('@/components/Dashboard/RunStatus.jsx', () => ({ useRunStatus: () => ({ loading: true, view: {} }) }))

const endpoint = 'https://user:token@203.0.113.8/live/key'
const provider = {
  account_id: 7, name: `Account ${endpoint}`, state: 'waiting_provider_limit',
  checking: 1, waiting: 2, skipped: 3, finished: 5, total: 8, failed: 1,
  dominant_wait_reason: 'active_viewers', wait_reason_counts: { active_viewers: 2 },
  capacity_explanation: { state: 'waiting', message: 'No free slots', operator_action: 'retry_later' },
  profile_slots: [
    { name: 'Sports', id: 8, shared_route: true, capacity_counted: false, used: 2, limit: 2, full: true,
      active_viewers: 1, real_viewers: 1, checking: 1, quality_checks: 1 },
    { name: `Reserve ${endpoint}`, id: 9, route_usable: false },
  ],
}

describe('Stream Checker', () => {
  it('announces the initial load without rendering empty results', () => {
    const html = render(<MemoryRouter><StreamChecker /></MemoryRouter>)
    expect(html).toContain('role="status"')
    expect(html).toContain('Loading Stream Checker')
    expect(html).not.toContain('No Dead Streams')
  })

  it('uses the same sorted snapshot for mobile cards and desktop rows, including loop phase', () => {
    const rows = [
      { id: 1, name: 'Small score', status: 'completed', score: 11 },
      { id: 2, name: 'High score', status: 'completed', score: 18 },
      { id: 3, name: 'Running now', status: 'checking' },
      { id: 4, name: 'Detect loop', status: 'probing' },
    ]
    for (const compact of [false, true]) {
      const current = step => render(<StreamProgress compact={compact} progress={{ step, streams_detail: rows }} />)
      const normal = current('Measuring')
      if (compact) {
        expect(normal.match(/<article /g)).toHaveLength(4)
        expect(normal).not.toContain('<table')
      } else {
        expect(normal).toContain('aria-rowcount="5"')
        expect(normal).not.toContain('<article')
      }
      expect(normal.indexOf('Running now')).toBeLessThan(normal.indexOf('High score'))
      expect(normal.indexOf('High score')).toBeLessThan(normal.indexOf('Small score'))
      const loop = current('Loop testing')
      expect(loop.indexOf('Detect loop')).toBeLessThan(loop.indexOf('High score'))
    }
    expect(rows.map(row => row.id)).toEqual([1, 2, 3, 4])
  })

  it('preserves diagnostics, measured parameters and privacy without hover', () => {
    const streams_detail = [{
      id: 9, name: `Backup ${endpoint}`, status: 'low_quality', m3u_account: `Source ${endpoint}`,
      reserved_profile_name: `Route ${endpoint}`, reserved_profile_id: 5, reserved_profile_limit: 0,
      quality_reason_detail: 'fps_below_threshold', quality_reason_context: { actual: 24, threshold: 25 },
      audio_health: { reason: 'none', warnings: ['left_silent'] },
      provider_check: { mode: 'custom', duration_s: 15, wait_s: 4 }, resolution: '1920x1080',
      bitrate: 3456, fps: 24, video_codec: 'h264', audio_codec: 'aac',
    }]
    for (const compact of [true, false]) {
      const html = render(<StreamProgress compact={compact} progress={{ streams_detail }} />)
      for (const text of ['Low Quality', '24 fps &lt; 25 fps', 'ID: 5', 'Limit: unlimited',
        '1920x1080', '3456 kbps', 'Capacity wait', 'Silent left channel', '[hidden endpoint]']) {
        expect(html).toContain(text)
      }
      expect(html).not.toContain('user:token')
      expect(html).not.toContain('203.0.113.8')
    }
  })

  it.each([
    ['viewer_preempted', 'Preempted', 'Viewer needed this profile'],
    ['provider_limit_wait_timeout', 'Skipped', 'Provider wait timed out'],
    ['incomplete_bitrate', 'Needs Recheck', 'Needs bitrate recheck'],
    ['waiting_provider_limit', 'Waiting', 'Provider capacity unavailable'],
  ])('shows status and cause on a %s card', (status, label, reason) => {
    const html = render(<StreamProgress compact progress={{ streams_detail: [{ id: 9, name: 'Source 9', status }] }} />)
    expect(html).toContain(label)
    expect(html.toLowerCase()).toContain(reason.toLowerCase())
    expect(html).toContain('Stream details')
  })

  it('bounds mobile rendering for large lists without changing the order', () => {
    const streams_detail = Array.from({ length: 205 }, (_, id) => ({ id, name: `Feed ${id}`, status: 'pending' }))
    const html = render(<StreamProgress compact progress={{ streams_detail }} />)
    expect(html.match(/<article /g)).toHaveLength(12)
    expect(html).toContain('Page 1 of 18 · 205 total')
    expect(html).toContain('Feed 11')
    expect(html).not.toContain('Feed 12')
    expect(html).toContain('Next')
  })

  it('only mounts a live countdown for an active probe with a known duration', () => {
    const streams_detail = [
      { id: 1, status: 'checking', started_at: new Date().toISOString(), provider_check: { duration_s: 45 } },
      { id: 2, status: 'checking' },
      { id: 3, status: 'completed', started_at: new Date().toISOString(), provider_check: { duration_s: 45 } },
    ]
    const html = render(<StreamProgress compact progress={{ streams_detail }} />)
    expect(html.match(/role="timer"/g)).toHaveLength(1)
    expect(html).toContain('Estimated time remaining')
  })
})

describe('provider progress', () => {
  it('exposes capacity context, IDs and viewer counts in the mobile cards', () => {
    const html = render(<ProviderProgress compact providers={[provider]} summary={{ waiting_streams: 2 }} />)
    expect(html).toContain('Viewer slots (2)')
    expect(html).toContain('1 checking · 2 waiting · 5/8 done')
    expect(html).toContain('No free slots')
    expect(html).toContain('Retry later')
    expect(html).toContain('Profile Matrix')
    expect(html).not.toContain('user:token')
    const slots = render(<ProfileCards rows={getProfileSlotMatrixRows([provider])} />)
    for (const text of ['Account ID', 'Profile ID', 'Real viewers', 'Quality checks', '2/2 used',
      'Shared credential route alias', 'Route unavailable', 'Profile details']) expect(slots).toContain(text)
    expect(slots).not.toContain('user:token')
  })

  it('keeps desktop accounts and hover information without a second mobile list', () => {
    const html = render(<ProviderProgress providers={[provider]} summary={{}} />)
    expect(html).toContain('Sports: 2/2')
    expect(html).toContain('Viewer slots (2)')
    expect(html).not.toContain('203.0.113.8')
    expect(html).not.toContain('Account details')
  })

  it('keeps long provider and profile lists bounded in their original order', () => {
    const providers = Array.from({ length: 20 }, (_, id) => ({ ...provider, account_id: id + 1, name: `Provider-${id}` }))
    const html = render(<ProviderProgress compact providers={providers} summary={{}} />)
    expect(html).toContain('Page 1 of 4 · 20 total')
    expect(html).toContain('Provider-5')
    expect(html).not.toContain('Provider-6')
    const slots = render(<ProfileCards rows={getProfileSlotMatrixRows(providers)} />)
    expect(slots).toContain('Page 1 of 4 · 40 total')
    expect(slots.match(/<article /g)).toHaveLength(12)
  })
})

describe('dead stream actions', () => {
  const panel = props => render(<DeadStreamsPanel streams={[]} total={0} pagination={{}} {...props} />)
  it('separates unloaded, loading and failed requests from an actual empty response', () => {
    for (const [state, label] of [['idle', 'Select Refresh'], ['loading', 'Loading dead streams'],
      ['failed', 'Dead streams unavailable']]) {
      const html = panel({ state })
      expect(html).toContain(label)
      expect(html).not.toContain('No Dead Streams')
    }
    expect(panel({ state: 'ready' })).toContain('No Dead Streams')
  })

  it('keeps Revive accessible before details and protects endpoints in action labels', () => {
    const html = panel({ state: 'ready', compact: true, total: 1,
      streams: [{ stream_name: `Test ${endpoint}`, url: endpoint, reason: 'silent_audio' }] })
    expect(html).toContain('Silent audio on all tracks')
    expect(html).toContain('aria-label="Revive Test [hidden endpoint]"')
    expect(html.indexOf('Revive Test')).toBeLessThan(html.indexOf('<details'))
    expect(html).not.toContain('user:token')
    expect(html).toContain('aria-haspopup="dialog"')
  })

  it('requires an explicit dialog for clearing queued work and prevents duplicate actions', () => {
    const confirm = vi.fn()
    const html = render(<ConfirmClear label="Clear Queue" title="Clear?" busy onConfirm={confirm}>Stop</ConfirmClear>)
    expect(html).toContain('aria-haspopup="dialog"')
    expect(html).toContain('disabled=""')
    expect(confirm).not.toHaveBeenCalled()
  })

  it('uses native keyboard controls and a bounded window on the last page', () => {
    const html = render(<CheckerPages label="Dead streams" page={20} pages={20} total={400} />)
    expect(html.match(/<button /g)).toHaveLength(7)
    expect(html).toContain('aria-current="page"')
    expect(html).toContain('aria-label="Page 16"')
    expect(html).not.toContain('aria-label="Page 15"')
    expect(html).toContain('disabled=""')
  })
})
