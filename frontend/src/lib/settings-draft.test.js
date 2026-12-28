import { describe, expect, it } from 'vitest'
import { changedFields, channelOverlapLimit, channelOverlapPolicy, connectionTestReducer, editableSettings, settingsChanges, settingsErrors } from './settings-draft.js'

describe('connection tests', () => {
  const started = id => ({ type: 'testing', request: id })
  const completed = id => ({ type: 'done', request: id, result: { success: true } })
  it('invalidates both successful and in-flight tests on edit', () => {
    const running = connectionTestReducer(null, started(1))
    const success = connectionTestReducer(running, completed(1))
    expect(success.result.success).toBe(true)
    expect(connectionTestReducer(success, { type: 'edited' })).toEqual({ stale: true })
    const edited = connectionTestReducer(running, { type: 'edited' })
    expect(connectionTestReducer(edited, completed(1))).toEqual({ stale: true })
    expect(connectionTestReducer(connectionTestReducer(running, { type: 'clear' }), completed(1))).toBeNull()
  })
  it('ignores a late response even if a replacement test is already running', () => {
    const newer = connectionTestReducer(connectionTestReducer(null, started(1)), started(2))
    expect(connectionTestReducer(newer, completed(1))).toBe(newer)
    expect(connectionTestReducer(newer, completed(2)).result.success).toBe(true)
  })
})

describe('settings change review', () => {
  it('saves auto-resume independently of regular automation and channel overlap', () => {
    const saved = { regular_automation_enabled: false, auto_resume_full_check: true, allow_channel_overlap: true }
    const draft = { ...saved, auto_resume_full_check: false }
    const changes = settingsChanges({ automation: saved }, { automation: draft })
    expect(changes).toEqual([expect.objectContaining({
      label: 'Auto-resume Full Checks after restart', from: 'On', to: 'Off',
    })])
    expect(changedFields(changes, 'automation', draft)).toEqual({ auto_resume_full_check: false })
  })

  it('maps one visible overlap choice to an opt-in and integer limit while preserving unrelated switches', () => {
    const initial = { regular_automation_enabled: false, allow_channel_overlap: false, channel_overlap_limit: 4 }
    expect(channelOverlapLimit(initial)).toBe(1)
    for (const limit of [2, 3, 4]) {
      const automation = { ...initial, ...channelOverlapPolicy(limit) }
      const changes = settingsChanges({ automation: initial }, { automation })
      expect(changes).toEqual([expect.objectContaining({ label: 'Channel overlap (experimental)',
        from: '1 channel (off)', to: limit + ' channels' })])
      expect(changedFields(changes, 'automation', automation)).toEqual({ allow_channel_overlap: true, channel_overlap_limit: limit })
      expect(settingsErrors({ automation })).toEqual([])
      const reverted = { ...automation, ...channelOverlapPolicy(1) }
      expect(settingsChanges({ automation: initial }, { automation: reverted })).toEqual([])
      const disable = settingsChanges({ automation }, { automation: reverted })
      expect(changedFields(disable, 'automation', reverted)).toEqual({ allow_channel_overlap: false })
    }
  })

  it('leaves legacy enabled configurations at two and only saves the limit on an explicit change', () => {
    const legacy = { allow_channel_overlap: true }
    expect(channelOverlapLimit(legacy)).toBe(2)
    expect(settingsChanges({ automation: legacy }, { automation: channelOverlapPolicy(2) })).toEqual([])
    const draft = { ...legacy, run_all_due_periods: true }
    const changes = settingsChanges({ automation: legacy }, { automation: draft })
    expect(changedFields(changes, 'automation', draft)).toEqual({ run_all_due_periods: true })
    const update = settingsChanges({ automation: legacy }, { automation: channelOverlapPolicy(4) })
    expect(changedFields(update, 'automation', channelOverlapPolicy(4))).toEqual({ allow_channel_overlap: true, channel_overlap_limit: 4 })
    for (const invalid of [-1, 0, 1, 2.5, 5, '3', true]) {
      expect(settingsErrors({ automation: { ...legacy, channel_overlap_limit: invalid } })).toHaveLength(1)
    }
  })

  it('does not expose credentials, private endpoints or account names in previews', () => {
    const initial = editableSettings('connection', { password: 'secret', api_key: 'secret' })
    expect(initial.password).toBe('')
    expect(initial.api_key).toBe('')
    const saved = { connection: initial, openstream: editableSettings('openstream', {}) }
    const draft = { connection: { ...initial, username: 'secret', password: 'secret', base_url: 'secret' },
      openstream: { api_key: 'secret', test_url: 'secret' } }
    const changes = settingsChanges(saved, draft)
    expect(changes).toHaveLength(5)
    expect(JSON.stringify(changes)).not.toContain('secret')
    expect(settingsChanges(saved, saved)).toEqual([])
  })
  it('only submits changed global fields and retains unrelated changes after partial success', () => {
    const saved = { automation: { run_all_due_periods: false, regular_automation_enabled: false }, scheduling: { udi_refresh_schedule: null } }
    const draft = { automation: { ...saved.automation, run_all_due_periods: true }, scheduling: { udi_refresh_schedule: { type: 'interval', value: 120 } } }
    const changes = settingsChanges(saved, draft)
    expect(changedFields(changes, 'automation', draft.automation)).toEqual({ run_all_due_periods: true })
    expect(settingsChanges({ ...saved, scheduling: draft.scheduling }, draft)).toEqual([expect.objectContaining({ section: 'automation' })])
  })
  it('validates intervals without treating midnight-spanning windows as a conflict', () => {
    const automation = { maintenance_window_enabled: true, maintenance_window_start: '22:00', maintenance_window_end: '04:00' }
    expect(settingsErrors({ automation })).toEqual([])
    expect(settingsErrors({ automation: { ...automation, maintenance_window_end: '22:00' } })).toHaveLength(1)
    expect(settingsErrors({ scheduling: { udi_refresh_schedule: { type: 'interval', value: 13 } } })).toHaveLength(1)
    expect(settingsErrors({ scheduling: { udi_refresh_schedule: null } })).toEqual([])
  })
})
