import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { api } from '@/services/api.js'
import { currentTelemetryResult, resolveTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import Changelog, { initialChangelogFilters, loadChangelogPage } from './Changelog.jsx'
import StatsDashboard, { fetchAnalyticsRows } from './StatsDashboard.jsx'

afterEach(() => vi.restoreAllMocks())

describe('changelog pagination', () => {
  it('sends both filters to the server and uses its result and page counts', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({
      data: { data: [{ id: 21 }], total: 11, total_pages: 2 },
    })
    const signal = new AbortController().signal
    const action = 'single_channel_check'
    const source = 'teamarr_preflight'
    expect(await loadChangelogPage({ days: 1, action, source }, 2, signal)).toEqual({
      entries: [{ id: 21 }], total: 11, totalPages: 2,
    })
    expect(get).toHaveBeenCalledWith('/changelog', {
      params: { action, source, days: 1, page: 2, limit: 10 }, signal,
    })
  })

  it('clears both query fields on reset and keeps filter controls available', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: { data: [], total: 0, total_pages: 0 } })
    const signal = new AbortController().signal
    expect(await loadChangelogPage(initialChangelogFilters, 1, signal)).toEqual({
      entries: [], total: 0, totalPages: 0,
    })
    expect(get).toHaveBeenCalledWith('/changelog', { params: { days: 7, page: 1, limit: 10 }, signal })
    const html = renderToStaticMarkup(<Changelog />)
    for (const label of ['Reset filters', 'Filter by action', 'Filter by source']) expect(html).toContain(label)
  })
})

describe('analytics and activity request lifecycle', () => {
  it('exposes an accessible date range target for help links', () => {
    const html = renderToStaticMarkup(<StatsDashboard />)
    expect(html).toContain('id="history-range"')
    expect(html).toContain('aria-label="Analytics date range"')
  })

  it.each(['resolve', 'reject'])('discards a late %s after changing channels', async outcome => {
    let settle
    const oldRequest = { load: () => new Promise((resolve, reject) => {
      settle = () => outcome === 'resolve' ? resolve(['old channel']) : reject(new Error('late error'))
    }) }
    const publish = vi.fn()
    const controller = new AbortController()
    const oldResult = resolveTelemetryRequest(oldRequest, controller.signal, publish)
    controller.abort()
    const active = { load: async () => ['new channel'] }
    await resolveTelemetryRequest(active, new AbortController().signal, publish)
    settle()
    await oldResult
    expect(publish).toHaveBeenCalledTimes(1)
    const result = publish.mock.calls[0][0]
    expect(currentTelemetryResult(active, result).data).toEqual(['new channel'])
    expect(currentTelemetryResult({ ...active }, result)).toEqual({ loading: true, failed: false, data: null })
  })

  it('clears old results when a range request fails and permits a retry', async () => {
    const get = vi.spyOn(api, 'get')
      .mockResolvedValueOnce({ data: { success: false } })
      .mockResolvedValueOnce({ data: { success: true, data: [{ timestamp: '2026-01-02T03:04:00Z' }] } })
    const path = '/telemetry/channels/3?days=1'
    const load = signal => fetchAnalyticsRows(path, signal)
    const publish = vi.fn()
    const signal = new AbortController().signal
    await resolveTelemetryRequest({ load }, signal, publish)
    expect(publish.mock.calls[0][0]).toMatchObject({ failed: true, loading: false, data: null })
    await resolveTelemetryRequest({ load }, signal, publish)
    expect(get).toHaveBeenLastCalledWith(path, { signal })
    expect(publish.mock.calls[1][0]).toMatchObject({
      failed: false, loading: false, data: [{ timeLabel: expect.any(String) }],
    })
  })
})
