import { describe, it, expect, vi } from 'vitest'
import { liveRun, queueTiming, readRunStatus } from './live-run.js'

const now = Date.parse('2026-01-02T03:04:05Z')
const queue = {
  completed: 3, failed: 1, queue_size: 4, in_progress: 2,
  analyzed_streams_count: 7, processed_streams_count: 10, total_streams_count: 20,
  wait_reasons: ['provider_capacity', 'viewers', 'global_limit'],
  eta_window: { min_seconds: 120, max_seconds: 300, confidence: 'medium' },
}

describe('shared checker and automation state', () => {
  it('does not present a legacy result total that includes reused streams as fresh probes', () => {
    const run = { state: 'running', stage: 'reporting', counts: { streams_analyzed: 5 } }
    expect(liveRun({ run_status: run }, {}, now).streams).toBe('5 stream results')
  })

  it('uses the queue immediately during quality checking, including failed channels', () => {
    const automation = { run_status: { state: 'running', stage: 'quality_checking', progress: { percent: 100 } } }
    const start = liveRun(automation, { queue: { in_progress: 1, queue_size: 9 } }, now)
    expect(start.percent).toBe(0)
    expect(start.channels).toBe('0/10 channels')
    const view = liveRun(automation, { queue }, now)
    expect(view.percent).toBe(40)
    expect(view.channels).toBe('4/10 channels')
    expect(view.streams).toContain('10/20 streams processed · 7 measured')
    expect(view.wait).toMatch(/provider.*Viewer.*Global/)
    expect(view.timing.end).toBeTruthy()
    expect(view.timing.remaining).toMatch(/2m.*5m/)
    expect(view.timing.confidence).toBe('medium')
  })

  it('keeps checkpoint channels in cumulative progress and labels remaining batch streams', () => {
    const run = { state: 'running', stage: 'quality_checking', channel_overlap_enabled: true,
      progress: { current: 40, total: 100, percent: 40 } }
    const remaining = { ...queue, completed: 0, failed: 0, in_progress: 1, queue_size: 59,
      channel_overlap_enabled: false }
    const view = liveRun({ run_status: run }, { queue: remaining }, now)
    expect(view).toMatchObject({ channels: '40/100 channels', percent: 40, overlap: false })
    expect(view.streams).toContain('Current batch · 10/20 streams processed · 7 measured')
    expect(view.timing.remaining).toMatch(/2m.*5m/)
    const next = liveRun({ run_status: { ...run, progress: { current: 44, total: 100 } } },
      { queue: { ...remaining, completed: 4, queue_size: 55 } }, now)
    expect(next).toMatchObject({ channels: '44/100 channels', percent: 44 })
    const legacy = liveRun({ run_status: { ...run, progress: undefined, current: 44, total: 100 } }, { queue }, now)
    expect(legacy).toMatchObject({ channels: '44/100 channels', percent: 44, overlap: true })
  })

  it('does not present completed matching work as progress while selecting channels', () => {
    const run = { state: 'running', stage: 'quality_queueing', progress: { current: 9000, total: 9000, percent: 100 } }
    expect(liveRun({ run_status: run }, {}, now)).toMatchObject({
      channels: 'Selecting channels', percent: null, selecting: true, timing: { remaining: 'ETA unknown' },
    })
  })

  it('keeps queue, scheduler, matching, paused and complete work distinct', () => {
    expect(liveRun({ running: true }, {}, now).active).toBe(false)
    expect(liveRun({}, { queue }, now).label).toBe('Stream Checker queue')
    const run = { state: 'running', stage: 'stream_matching', progress: { percent: 15, total: 9999 } }
    expect(liveRun({ run_status: run }, { queue }, now)).toMatchObject({
      label: 'Full Check', percent: 15, channels: 'Channels unknown', measuring: false,
    })
    expect(liveRun({ run_status: { state: 'paused', progress: { current: 55, total: 291 } } }, {}, now))
      .toMatchObject({ label: 'Full Check paused', channels: '55/291 channels', paused: true, active: true })
    expect(liveRun({ run_status: { state: 'completed' } }, { queue: { completed: 9 } }, now).active).toBe(false)
  })

  it('never shows a stale estimate and accepts legacy ETA values', () => {
    expect(liveRun(null, { queue }, now)).toMatchObject({ unavailable: true, timing: { remaining: 'ETA unknown' } })
    expect(liveRun({}, { queue }, now, true).outdated).toBe(true)
    expect(queueTiming({ eta_seconds: 60 }, now).remaining).toContain('remaining')
    expect(queueTiming({ eta_window: { min_seconds: -3, max_seconds: 4 } }, now).end).toBeNull()
  })

  it('requests each status once, reusing embedded progress', async () => {
    const automation = { getStatus: vi.fn().mockResolvedValue({ data: { run_status: { state: 'idle' } } }) }
    const checker = { getStatus: vi.fn().mockResolvedValue({ data: { queue, progress: { current_stream: 5 } } }),
      getProgress: vi.fn() }
    const snapshot = await readRunStatus(automation, checker, new AbortController().signal)
    expect(checker.getStatus).toHaveBeenCalledTimes(1)
    expect(automation.getStatus).toHaveBeenCalledTimes(1)
    expect(checker.getProgress).not.toHaveBeenCalled()
    expect(snapshot.streamCheckerStatus.progress.current_stream).toBe(5)
  })
})
