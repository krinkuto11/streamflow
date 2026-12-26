import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { renderToStaticMarkup } from 'react-dom/server'
import { NotificationBell, NotificationList } from './Notifications.jsx'
import { markRead, notificationItems, readMarkers } from '@/lib/notifications.js'
import { ResultCard } from '@/components/ResultCard.jsx'

const run = { id: 8, kind: 'automation_run', outcome: 'completed', at: 1000, raw: 'private' }
const warning = { kind: 'cooldown', at: 2000, first: 1500, count: 2, message: 'private' }
const feed = { runs: [run], warnings: [warning, { ...warning, kind: 'watcher_limit' }] }

afterEach(() => vi.unstubAllGlobals())

describe('Notifications', () => {
  it('orders by last observation and ignores free text, unknown actions and malformed links', () => {
    const items = notificationItems({
      runs: [run, run, { ...run, id: -1 }, { ...run, id: 'private' }, { ...run, outcome: 'constructor' }],
      warnings: [warning, { ...warning, kind: '__proto__' }, { ...warning, first: 4000 }],
    })
    expect(items.map(i => i.to)).toEqual(['/settings#connection', '/changelog?run_id=8'])
    expect(items[0].repeats).toBe(2)
    expect(JSON.stringify(items)).not.toContain('private')
    expect(notificationItems(null)).toEqual([])
    expect(notificationItems({ runs: [null, { ...run, at: Number.MAX_SAFE_INTEGER }], warnings: [{}] })).toEqual([])
  })

  it('leaves repeated observations read until a new incident starts', () => {
    const id = item => notificationItems({ warnings: [item] })[0].key
    expect(id(warning)).toBe(id({ ...warning, at: 3000, count: 3 }))
    expect(id(warning)).not.toBe(id({ ...warning, first: 2000 }))
  })

  it('stores only bounded read markers and tolerates malformed or unavailable storage', () => {
    let saved = 'broken'
    vi.stubGlobal('localStorage', {
      getItem: () => saved,
      setItem: (_, value) => { saved = value },
    })
    expect(readMarkers()).toEqual([])
    saved = '["private", "run:8:1000", 5]'
    const keys = notificationItems(feed).map(i => i.key)
    expect(markRead([], keys)).toHaveLength(3)
    expect(saved).not.toContain('private')
    expect(readMarkers()).toContain('run:8:1000')
    markRead([], Array.from({ length: 60 }, (_, i) => 'run:' + (i + 1) + ':1234'))
    expect(readMarkers()).toHaveLength(48)
    vi.stubGlobal('localStorage', null)
    expect(markRead([], keys)).toEqual(keys)
    expect(readMarkers()).toEqual([])
  })

  it('retains a visible read warning across more than 48 new runs and keeps unread ones unread', () => {
    vi.stubGlobal('localStorage', null)
    const visible = ['cooldown:1500', 'watcher_limit:2000']
    let read = [visible[0]]
    for (let i = 1; i < 80; i++) read = markRead(read, ['run:' + i + ':1234'], visible)
    expect(read).toHaveLength(48)
    expect(read).toContain(visible[0])
    expect(read).not.toContain(visible[1])
  })

  it('has a named trigger in both layouts and keeps startup links limited to connection settings', () => {
    for (const compact of [false, true]) {
      const bell = renderToStaticMarkup(<NotificationBell center={{ unread: 2 }} compact={compact} />)
      expect(bell).toContain('aria-label="Notifications, 2 unread"')
      expect(bell).toContain('aria-haspopup="dialog"')
    }
    const render = disabled => renderToStaticMarkup(<MemoryRouter>
      <NotificationList navigationDisabled={disabled} items={notificationItems(feed)} />
    </MemoryRouter>)
    expect(render(true)).toContain('href="/settings#connection"')
    expect(render(true)).not.toContain('href="/changelog')
    expect(render(false)).toContain('href="/shadow-monitor#max_concurrent_watchers"')
    expect(render(false)).toContain('Mark as read')
    expect(render(false)).toContain('Observed 2 times')
    expect(render(false)).not.toContain('private')
  })
})

it('names each result and its native disclosure, keeping status, cause and actions visible', () => {
  const html = renderToStaticMarkup(<ResultCard title="Example" reason="Offline" status="Failed"
    actions={<button>Retry</button>}><p>More</p></ResultCard>)
  const [visible, disclosure] = html.split('<details')
  expect(visible).toContain('aria-labelledby')
  expect(visible).toContain('Failed')
  expect(visible).toContain('Offline')
  expect(visible).toContain('Retry')
  expect(disclosure).toContain('<summary aria-labelledby')
  expect(disclosure).toContain('More')
})
