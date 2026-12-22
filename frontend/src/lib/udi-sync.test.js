import { describe, expect, it } from 'vitest'
import { getInventoryWarning } from './udi-sync.js'

describe('Dispatcharr inventory warning', () => {
  it('disappears on recovery and supports older APIs', () => {
    expect(getInventoryWarning(undefined)).toBeNull()
    expect(getInventoryWarning({ degraded: false, age_seconds: 900 })).toBeNull()
  })

  it('explains why the previous inventory is retained and how to retry', () => {
    const warning = getInventoryWarning({
      degraded: true, reason: 'hidden_channels_unavailable', age_seconds: 64,
    })
    expect(warning).toContain('managed hidden channels')
    expect(warning).toContain('1m 4s')
    expect(warning).toContain('Reload UDI')
  })

  it('never displays raw error values or an unknown age', () => {
    const warning = getInventoryWarning({ degraded: true, reason: 'raw error', age_seconds: null })
    expect(warning).toContain('incremental update failed')
    expect(warning).not.toContain('raw error')
    expect(warning).not.toContain('ago')
  })
})
