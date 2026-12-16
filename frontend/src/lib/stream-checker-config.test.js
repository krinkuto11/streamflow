import { describe, expect, it } from 'vitest'
import { streamCheckerConfigReducer as reduce } from './stream-checker-config.js'

const config = {
  stream_analysis: { hardware_acceleration: { enabled: false }, ffmpeg_duration: 30 },
  queue: { start_mode: 'first', max_channels_per_run: 50 },
}
const original = { config, draft: null }
const edit = { type: 'edit' }
const cancel = { type: 'cancel' }
const toggle = { type: 'change', path: 'stream_analysis.hardware_acceleration.enabled', value: true }
const changeDuration = { type: 'change', path: 'stream_analysis.ffmpeg_duration', value: 15 }

describe('Stream Checker settings drafts', () => {
  it('discards a cancelled hardware change before the next duration edit', () => {
    const changed = [edit, toggle].reduce(reduce, original)
    expect(changed.draft.stream_analysis.hardware_acceleration.enabled).toBe(true)
    expect(changed.config.stream_analysis.hardware_acceleration.enabled).toBe(false)
    const cancelled = reduce(changed, cancel)
    expect(cancelled.draft).toBeNull()
    const next = [edit, changeDuration].reduce(reduce, cancelled)
    expect(next.draft.stream_analysis).toEqual({ hardware_acceleration: { enabled: false }, ffmpeg_duration: 15 })
  })

  it('preserves active edits over refresh and restores the latest saved settings on cancel', () => {
    const latest = { ...config, pipeline_mode: 'updated' }
    const state = [edit, toggle, { type: 'loaded', config: latest }].reduce(reduce, original)
    expect(state.draft.stream_analysis.hardware_acceleration.enabled).toBe(true)
    expect([cancel, edit].reduce(reduce, state).draft).toEqual(latest)
  })

  it('keeps independently saved queue fields when the draft is discarded', () => {
    const queue = { start_mode: 'channel', start_channel_id: 7 }
    const state = [edit, toggle, { type: 'queueSaved', queue }].reduce(reduce, original)
    expect(state.draft.queue).toEqual({ ...config.queue, ...queue })
    expect(reduce(state, cancel).config).toEqual({ ...config, queue: state.draft.queue })
  })

  it('uses the normalized response for the next edit even if the follow-up refresh fails', () => {
    const saved = { ...config, stream_analysis: { ...config.stream_analysis, ffmpeg_duration: 20 } }
    const state = [edit, changeDuration, { type: 'saved', config: saved }].reduce(reduce, original)
    expect(state.draft).toBeNull()
    expect(reduce(state, edit).draft).toEqual(saved)
  })
})
