import { describe, expect, it } from 'vitest'
import { ruleRemovalDescription } from './Scheduling.jsx'

describe('delete rule confirmation', () => {
  it('names the rule and counts only scheduled events linked by rule ID across all pages', () => {
    const rule = { id: 'one', name: 'Weekend sport' }
    const events = [
      { auto_create_rule_id: 'one' },
      ...Array.from({ length: 20 }, () => ({ auto_create_rule_id: 'different' })),
      {},
      { auto_create_rule_id: 'one' },
    ]
    const message = ruleRemovalDescription(rule, events)
    expect(message).toContain('Weekend sport')
    expect(message).toContain('2 linked events')
    expect(message).toContain('all scheduled events created by this rule')
    expect(ruleRemovalDescription(rule, [])).toContain('0 linked events')
  })
})
