import { describe, expect, it } from 'vitest'
import { changedFields, connectionTestReducer, editableSettings, settingsChanges, settingsErrors } from './settings-draft.js'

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
