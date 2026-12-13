import { afterEach, describe, expect, it, vi } from 'vitest'
import { createShadowMonitorPoller } from './shadow-monitor-poller.js'

function setup() {
  vi.useFakeTimers()
  const doc = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  const api = {
    getConfig: vi.fn().mockResolvedValue({ data: { enabled: true } }),
    getStatus: vi.fn().mockResolvedValue({ data: { running: true } }),
  }
  const onConfig = vi.fn()
  const onStatus = vi.fn()
  const onError = vi.fn()
  const poller = createShadowMonitorPoller({ document: doc, api, onStatus, onConfig, onError })
  const visibility = state => {
    doc.visibilityState = state
    doc.dispatchEvent(new Event('visibilitychange'))
  }
  poller.start()
  return { api, poller, onStatus, onConfig, onError, visibility }
}

afterEach(() => vi.useRealTimers())

describe('Shadow Monitor requests', () => {
  it('cancels both initial reads and retries on visibility without accepting stale data', async () => {
    const { api, onStatus, onConfig, visibility } = setup()
    let finish
    api.getConfig.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await vi.advanceTimersByTimeAsync(0)
    visibility('hidden')
    expect(api.getConfig.mock.calls[0][0].signal.aborted).toBe(true)
    expect(api.getStatus.mock.calls[0][0].signal.aborted).toBe(true)
    finish({ data: { enabled: false } })
    await vi.advanceTimersByTimeAsync(10000)
    expect(onConfig).not.toHaveBeenCalled()
    expect(onStatus).not.toHaveBeenCalled()
    visibility('visible')
    await vi.advanceTimersByTimeAsync(0)
    expect(onConfig).toHaveBeenCalledWith({ enabled: true })
    expect(onStatus).toHaveBeenCalledTimes(1)
  })

  it('waits for a slow read to settle and ignores its answer after an action', async () => {
    const { api, poller, onStatus, onConfig } = setup()
    await vi.advanceTimersByTimeAsync(0)
    let finish
    api.getStatus.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await vi.advanceTimersByTimeAsync(20000)
    expect(api.getStatus).toHaveBeenCalledTimes(2)
    expect(api.getConfig).toHaveBeenCalledTimes(1)
    poller.stop()
    expect(api.getStatus.mock.calls[1][0].signal.aborted).toBe(true)
    poller.requestConfig()
    poller.start()
    await vi.advanceTimersByTimeAsync(6000)
    expect(api.getStatus).toHaveBeenCalledTimes(2)
    finish({ data: { running: false } })
    await vi.advanceTimersByTimeAsync(1)
    expect(onStatus).not.toHaveBeenCalledWith({ running: false })
    expect(onStatus).toHaveBeenCalledTimes(2)
    expect(onConfig).toHaveBeenCalledTimes(2)
    poller.stop()
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.getStatus).toHaveBeenCalledTimes(3)
  })

  it('retries the full initial pair after a failed config read', async () => {
    const { api, onError, onStatus, onConfig } = setup()
    api.getConfig.mockRejectedValueOnce(new Error('offline'))
    await vi.advanceTimersByTimeAsync(4999)
    expect(onError).toHaveBeenCalledOnce()
    expect(onStatus).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(onConfig).toHaveBeenCalledOnce()
    expect(onStatus).toHaveBeenCalledOnce()
  })
})
