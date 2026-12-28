import { describe, expect, it } from 'vitest'
import {
  getTeamarrActiveChecksDetail,
  getTeamarrConcurrentCheckLimit,
  getTeamarrItemActivity,
  getTeamarrQueueWait,
} from './teamarr-preflight-status-display.js'

describe('teamarr preflight status display', () => {
  it('falls back to status config while edited config is still loading', () => {
    expect(getTeamarrConcurrentCheckLimit({
      editedConfig: null,
      status: { config: { max_concurrent_checks: 4 } },
      config: null,
    })).toBe(4)
  })

  it('uses a safe default when no config is available during a transient render', () => {
    expect(getTeamarrActiveChecksDetail({
      editedConfig: null,
      status: null,
      config: null,
    })).toBe('Limit 1')
  })

  it('describes queue-active checks instead of the configured limit', () => {
    expect(getTeamarrActiveChecksDetail({
      directActiveChecksCount: 1,
      queueActiveChecksCount: 2,
      editedConfig: { max_concurrent_checks: 5 },
    })).toBe('1 direct, 2 from queue')
  })

  it('only marks the same event and channel as queued or checking', () => {
    const event = { identity: 'game-1', dispatcharr_channel_id: 7, last_preflight_event: { type: 'preflight_queued' } }
    const entry = { identity: 'game-1', dispatcharr_channel_id: '7' }
    expect(getTeamarrItemActivity(event)).toBeNull()
    expect(getTeamarrItemActivity(event, [], [{ ...entry, identity: 'game-2' }])).toBeNull()
    expect(getTeamarrItemActivity(event, [], [{ ...entry, dispatcharr_channel_id: 8 }])).toBeNull()
    expect(getTeamarrItemActivity(event, [], [entry])).toBe('Queued')
    expect(getTeamarrItemActivity(event, [entry], [entry])).toBe('Checking')
  })

  const full = {
    view: { full: true },
    status: { run_status: { state: 'running' } },
    streamCheckerStatus: { sync_batch_execution_active: true, queue: { in_progress: 2 } },
  }

  it('explains the handoff only during actual Full Check channel work', () => {
    expect(getTeamarrQueueWait(full)).toContain('Active channel checks finish')
    expect(getTeamarrQueueWait({ ...full, streamCheckerStatus: {} }))
      .toBe('Waiting for Stream Checker. A Full Check is running.')
  })

  it('does not infer a blocking Full Check from old, paused, queued or parallel work', () => {
    for (const snapshot of [
      null, { ...full, stale: true }, { ...full, view: { full: true, outdated: true } },
      { ...full, view: { full: true, paused: true } },
      { ...full, status: { run_status: { state: 'queued' } } },
      { ...full, streamCheckerStatus: { ...full.streamCheckerStatus, parallel_checks: [{}] } },
    ]) expect(getTeamarrQueueWait(snapshot)).toBe('Waiting for Stream Checker.')
  })
})
