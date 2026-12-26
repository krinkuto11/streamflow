import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { RegexReview } from './RegexReview.jsx'
import { importPayload, RegexTransfer } from './RegexTransfer.jsx'

const source = { mode: 'merge', document: '{"patterns": {"1": {}}}' }
const review = {
  token: 'current', mode: 'merge', conflicts: [], counts: { changed: 1 }, rule_counts: { changed: 1 },
  channels: [{ id: '1', status: 'changed', before: { name: 'Old' }, after: { name: 'Alpha' }, rules: [{ status: 'changed' }] }],
  providers: { 8: 'Alpha' }, global_settings: { before: {}, after: {} },
}
const unnamed = { key: 'provider:8', reason: 'unnamed', current: 'Sample', channels: ['1', '3'] }
const different = { key: 'channel:2', reason: 'uuid', previous: 'Beta', current: 'Beta', channels: ['2'] }

describe('channel regex transfers', () => {
  it('keeps the existing entry points', () => {
    const html = renderToStaticMarkup(<RegexTransfer />)
    expect(html).toContain('Import Regex')
    expect(html).toContain('Export Regex')
  })

  it('never applies an unreviewed mode or an unknown ID', () => {
    expect(importPayload(source, null, [], false)).toBeNull()
    expect(importPayload(source, { ...review, token: null }, [], false)).toBeNull()
    expect(importPayload(source, { ...review, mode: 'replace' }, [], true)).toBeNull()
    const blocked = { ...review, conflicts: [{ ...unnamed, reason: 'unknown', current: null }] }
    expect(importPayload(source, blocked, ['provider:8'], false)).toBeNull()
    const html = renderToStaticMarkup(<RegexReview review={blocked} confirmed={[]} />)
    expect(html).toContain('Unknown IDs block the import')
    expect(html).toContain('Used by channels #1, #3')
    expect(html).not.toContain('type="checkbox"')
  })

  it('requires individual checks and sends the source file with its own preview token', () => {
    const pending = { ...review, conflicts: [unnamed, different] }
    expect(importPayload(source, pending, ['provider:8'], false)).toBeNull()
    expect(importPayload(source, pending, ['provider:8', 'channel:2'], false)).toEqual({
      ...source, token: 'current', confirmations: ['provider:8', 'channel:2'],
    })
    const html = renderToStaticMarkup(<RegexReview review={pending} confirmed={[]} />)
    for (const text of ['Check 2 identities', 'M3U account #8', 'Name missing', 'channel UUID differs',
      'Find reviewed channel', 'Alpha', 'Channel change type', 'rule changes']) expect(html).toContain(text)
  })

  it.each([0, 3])('requires full replacement confirmation for %s channel deletions', count => {
    const replace = { ...source, mode: 'replace' }
    const plan = { ...review, mode: 'replace', counts: { deleted: count },
      global_settings: { before: { case_sensitive: true }, after: { case_sensitive: false } } }
    expect(importPayload(replace, plan, [], false)).toBeNull()
    expect(importPayload(replace, plan, [], true)).toEqual({
      ...replace, token: 'current', confirmations: [], confirm_replace: count,
    })
    const html = renderToStaticMarkup(<RegexReview review={plan} confirmed={[]} replace={false} onReplace={() => {}} />)
    expect(html).toContain('including deletion of ' + count + ' channel configurations')
    expect(html).toContain('Case-sensitive matching · On → Off')
  })
})
