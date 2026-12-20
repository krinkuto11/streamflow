import { expect, it, vi } from 'vitest'
import { createVisiblePoller } from './visible-poller.js'

function setup(poll, intervalMs = () => null) {
  const timers = new Map()
  const doc = { visibilityState: 'visible', addEventListener: vi.fn(), removeEventListener: vi.fn() }
  let id = 0
  const poller = createVisiblePoller({
    document: doc, poll, intervalMs,
    setTimer(fn, delay) {
      timers.set(++id, { fn, delay })
      return id
    },
    clearTimer(key) { timers.delete(key) },
  })
  const tick = () => {
    const [key, timer] = timers.entries().next().value
    timers.delete(key)
    return timer.fn()
  }
  poller.start()
  return { poller, timers, tick }
}

it('coalesces overlapping manual refreshes, even after the session is inactive', async () => {
  let complete
  const poll = vi.fn().mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  const { poller, timers, tick } = setup(poll)
  const pending = tick()
  poller.refresh()
  poller.refresh()
  expect(timers.size).toBe(0)
  complete()
  await pending
  expect(timers.size).toBe(1)
  await tick()
  expect(timers.size).toBe(0)
  poller.refresh()
  await tick()
  expect(poll).toHaveBeenCalledTimes(3)
  poller.stop()
})

it('cancels work on session change without scheduling stale refreshes', async () => {
  let complete
  const poll = vi.fn(() => new Promise(resolve => { complete = resolve }))
  const { poller, timers, tick } = setup(poll, 2000)
  const pending = tick()
  poller.refresh()
  poller.stop()
  expect(poll.mock.calls[0][0].aborted).toBe(true)
  complete()
  await pending
  expect(timers.size).toBe(0)
})

it('changes intervals without creating another request chain', async () => {
  let delay = 3000
  const { poller, timers, tick } = setup(vi.fn(), () => delay)
  await tick()
  expect([...timers.values()].map(item => item.delay)).toEqual([3000])
  delay = 30000
  await tick()
  expect([...timers.values()].map(item => item.delay)).toEqual([30000])
  poller.stop()
})
