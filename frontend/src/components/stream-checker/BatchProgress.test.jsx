import { renderToStaticMarkup as render } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import Dashboard from '@/pages/Dashboard.jsx'
import { useRunStatus } from '@/components/Dashboard/RunStatus.jsx'
import { liveRun } from '@/lib/live-run.js'
import { BatchProgress } from './BatchProgress.jsx'

vi.mock('@/components/Dashboard/RunStatus.jsx', () => ({ useRunStatus: vi.fn() }))

const status = { run_status: { state: 'running', stage: 'quality_checking', progress: { current: 218, total: 222 } } }
const queue = { completed: 152, failed: 2, in_progress: 2, queue_size: 2, queued: 2, total_queued: 158 }
const streamCheckerStatus = { checking: true, sync_batch_execution_active: true, queue }

describe('Resumed Full Check progress', () => {
  it('targets the waiting resume without offering to clear its independent event queue', () => {
    function page(resumed) {
      const automation = { run_status: { state: 'queued', stage: 'queued', resumed } }
      const checker = { checking: true, stream_checking_mode: true, queue: { in_progress: 1, queue_size: 1 } }
      const view = liveRun(automation, checker, 0)
      useRunStatus.mockReturnValue({ status: automation, streamCheckerStatus: checker, now: 0, view })
      return render(<MemoryRouter><Dashboard /></MemoryRouter>)
    }
    expect(page(true)).toContain('Stop Full Check')
    expect(page(true)).not.toContain('Stop queue')
    expect(page(false)).toContain('Stop queue')
  })

  it('uses the entire run for the main bar and scopes the smaller batch on both pages', () => {
    const view = liveRun(status, streamCheckerStatus, 0)
    useRunStatus.mockReturnValue({ status, streamCheckerStatus, now: 0, view })
    const dashboard = render(<MemoryRouter><Dashboard /></MemoryRouter>)
    const checker = render(<BatchProgress queue={queue} resumedBatch={view.resumedBatch} />)
    expect(dashboard).toContain('218/222 channels')
    expect(dashboard).toContain('Full Check channels')
    expect(dashboard).toContain('Channels processed')
    expect(dashboard).toContain('Progress since resume')
    expect(checker).toContain('Full Check · 222 channels')
    expect(checker).toContain('218 of 222 channels processed')
    for (const html of [dashboard, checker]) {
      expect(html).toContain('98%')
      expect(html).toContain('Since resume')
      expect(html).toContain('154/158 channels processed')
      expect(html).toContain('64 processed before resuming')
      expect(html).not.toContain('Checking 158 channels')
    }
  })

  it('keeps the fixed checkpoint offset when one status request sees the next completion first', () => {
    const ahead = { ...queue, completed: 153, queued: 1, queue_size: 1 }
    const view = liveRun(status, { ...streamCheckerStatus, queue: ahead }, 0)
    expect(view.resumedBatch).toEqual({ fullDone: 218, fullTotal: 222, before: 64, done: 155, total: 158 })
  })

  it('leaves normal batches unchanged and requires a valid, active automation reference', () => {
    const standard = { ...queue, queue_size: 66, queued: 66, total_queued: 222 }
    const view = liveRun(status, { ...streamCheckerStatus, queue: standard }, 0)
    expect(view.resumedBatch).toBeNull()
    const html = render(<BatchProgress queue={standard} resumedBatch={view.resumedBatch} />)
    expect(html).toContain('Checking 222 channels')
    expect(html).toContain('154 of 222 channels processed')
    expect(html).not.toContain('Since resume')
    for (const [run, checker, stale] of [
      [{}, streamCheckerStatus], [status, streamCheckerStatus, true],
      [status, { ...streamCheckerStatus, single_channel_check_active: true }],
      [status, { ...streamCheckerStatus, queue: { ...queue, total_queued: 222 } }],
      [{ run_status: { ...status.run_status, state: 'paused' } }, streamCheckerStatus],
      [{ run_status: { ...status.run_status, progress: { current: 20, total: 222 } } }, streamCheckerStatus],
    ]) expect(liveRun(run, checker, 0, stale).resumedBatch).toBeNull()
  })
})
