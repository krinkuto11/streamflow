import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { RunActions, RunActionEditor, runActionStatus, validateRunActions } from './RunActions.jsx'
import { actionTypes, availableSteps, newAction, sharedWarnings } from './run-action-steps.js'
import { api } from '@/services/api.js'

vi.mock('@/services/api.js', () => ({ api: { get: vi.fn() } }))

const restart = { id: 'one', kind: 'restart', target: 'service', timeout: 45, enabled: true, required: true, when: 'manual' }
const send = { id: 'two', kind: 'webhook', target: 'notify', timeout: 5, enabled: true, required: false, when: 'both' }
const paused = { id: 'three', kind: 'delay', seconds: 7, enabled: false }
const catalog = { mode: 'simulation', docker: ['service'], connections: [], webhooks: ['notify'] }
const saved = { id: '23', name: 'Evening', run_actions: { before: [restart, send] } }

function render(value, extra = {}) {
  return renderToStaticMarkup(<RunActionEditor value={value} profileId="24" data={{
    catalog, profiles: [saved], history: [], ...extra,
  }} />)
}

describe('profile run actions', () => {
  it('starts empty without a catalog dependency for existing profiles', () => {
    expect(validateRunActions(undefined)).toBeNull()
    expect(runActionStatus(undefined)).toBe('0 before · 0 after')
    const html = renderToStaticMarkup(<RunActions />)
    expect(html.match(/No actions configured\./g)).toHaveLength(2)
    expect(api.get).not.toHaveBeenCalled()
  })

  it('creates independent references and includes only kind-specific fields', () => {
    const webhook = newAction('webhook', 'notify')
    expect(newAction('webhook', 'notify').id).not.toBe(webhook.id)
    expect(newAction('check_api', 'unused')).not.toHaveProperty('target')
    expect(newAction('delay')).toMatchObject({ timeout: 30, seconds: 5 })
    const before = Object.keys(actionTypes).map(kind => newAction(kind, 'service'))
    expect(validateRunActions({ before })).toBeNull()
    expect(validateRunActions({ before: [send], after: [send] })).toBeNull()
    expect(runActionStatus({ before: [restart, paused], after: [send] })).toBe('1 before · 1 after')
  })

  it('uses the random bytes API on plain HTTP', () => {
    vi.stubGlobal('crypto', { getRandomValues: bytes => bytes.fill(33) })
    try {
      expect(newAction('wait_idle').id).toBe('21'.repeat(16))
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it.each([
    [[{ ...send, target: 'https://example.invalid' }], 'alias'],
    [[{ ...send, timeout: 0 }], 'Timeout'],
    [[{ ...send, timeout: 1.5 }], 'Timeout'],
    [[{ ...send, timeout: 901 }], 'Timeout'],
    [[{ ...paused, seconds: 6, timeout: 5 }], 'Delay'],
    [[{ ...paused, seconds: '' }], 'Delay'],
    [[{ ...restart, when: 'single' }], 'trigger'],
    [[send, send], 'once'],
    [Array(33).fill(send), '32'],
  ])('rejects invalid action fields and duplicates', (after, message) => {
    expect(validateRunActions({ after })).toContain(message)
  })

  it('offers saved IDs only once, without reusing IDs already scheduled for the same phase', () => {
    const another = { ...saved, id: '25' }
    expect(availableSteps([saved, another], [restart])).toEqual([
      { item: send, profile: 'Evening', phase: 'Before Run' },
    ])
    expect(availableSteps([saved], [])).toHaveLength(2)
  })

  it('warns about shared settings, target and ordering conflicts only for matching triggers', () => {
    const before = [send, { ...restart, id: 'same-target' }]
    expect(sharedWarnings({ before }, [saved], '24')).toEqual([
      'Before Run · manual · Evening (#23) · conflicting order',
    ])
    expect(sharedWarnings({ before }, [saved], '23')).toEqual([])
    expect(sharedWarnings({ after: before }, [saved], '24')).toEqual([])
    expect(sharedWarnings({ before: [send, { ...restart, when: 'scheduled' }] }, [saved], '24')).toEqual([])
    expect(sharedWarnings({ before: [{ ...restart, timeout: 10 }] }, [saved], '24')[0]).toContain('different settings')
    expect(sharedWarnings({ before: [restart, send] }, [saved], '24')).toEqual([])
    expect(sharedWarnings({ before: [{ ...send, id: 'separate', timeout: 80 }] }, [saved], '24')).toEqual([])
  })

  it('shows both phases, per-step keyboard controls, aliases and simulation guidance', () => {
    const html = render({ before: [send, restart], after: [paused] })
    for (const text of ['Simulation', 'Before Run (2 enabled)', 'After Run (0 enabled)', 'Enable Before Run step 1',
      'Move Before Run step 2 up', 'Reorder After Run step 1', 'Scheduled only', 'Manual only', 'Required', 'Optional',
      'Delay (seconds)', 'Timeout (seconds)', 'Use independent ID', 'notify', 'conflicting order', 'Evening (#23)']) {
      expect(html).toContain(text)
    }
    expect(html).not.toContain('type="url"')
    expect(html).not.toContain('type="password"')
  })

  it('explains unavailable aliases, uncertain delivery and profile attribution without serializing source data', () => {
    const html = render({ after: [send] }, {
      catalog: { mode: 'disabled', webhooks: [], headers: { token: 'private-value' } },
      history: [{ phase: 'after', profiles: ['23', '25'], run_id: 'sample', kind: 'webhook',
        state: 'unknown', reason: 'Connection closed', id: 'notify', at: '2026-01-02T03:04:05Z', raw: 'private-value' }],
    })
    for (const text of ['Disabled', 'alias is unavailable', 'Delivery uncertain', 'Verify the result',
      'Connection closed', 'Evening (#23)', 'Profile (#25)']) expect(html).toContain(text)
    expect(html).not.toContain('private-value')
  })
})
