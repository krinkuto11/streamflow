import { describe, expect, it } from 'vitest'

import {
  shadowMonitorNumberFields,
  shadowMonitorThresholdFields,
  validShadowNumber,
  watcherLimitField,
} from './shadow-monitor-config-fields.js'

describe('shadowMonitorNumberFields', () => {
  it('accepts whole watcher counts in the supported range and rejects invalid edits', () => {
    expect(watcherLimitField).toMatchObject({
      key: 'max_concurrent_watchers',
      label: 'Max concurrent watchers',
      defaultValue: 2,
      min: 1,
      max: 10,
    })
    for (const value of [1, 2, 4, 10]) expect(validShadowNumber(watcherLimitField, value)).toBe(true)
    for (const value of ['', undefined, null, NaN, 0, 1.5, 11]) expect(validShadowNumber(watcherLimitField, value)).toBe(false)
  })

  it('keeps viewer release timing visible and switch budgets hidden', () => {
    const viewerGrace = shadowMonitorNumberFields.find(field => field.key === 'viewer_left_grace_seconds')
    const cooldown = shadowMonitorNumberFields.find(field => field.key === 'channel_cooldown_seconds')
    const switchLimit = shadowMonitorNumberFields.find(field => field.key === 'max_switches_per_hour')

    expect(viewerGrace).toMatchObject({
      label: 'Viewer Grace',
      suffix: 'sec',
      min: 0,
      max: 10,
    })
    expect(viewerGrace.help).toMatch(/real viewer disappears/i)
    expect(validShadowNumber(viewerGrace, 0)).toBe(true)
    expect(viewerGrace.help).toMatch(/frequent channel switching/i)
    expect(viewerGrace.help).toMatch(/provider\/profile limits/i)
    expect(cooldown).toBeUndefined()
    expect(switchLimit).toBeUndefined()
  })

  it('hides low-level probe and threshold tuning from the normal page', () => {
    expect(shadowMonitorNumberFields.map(field => field.key)).toEqual([
      'max_concurrent_watchers',
      'viewer_left_grace_seconds',
    ])

    expect(shadowMonitorThresholdFields).toEqual([])
  })
})
