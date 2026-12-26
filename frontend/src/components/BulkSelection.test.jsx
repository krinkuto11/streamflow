import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { allowedSelection, BulkSelection, selectionScope } from './BulkSelection.jsx'

const channels = [{ id: 1, name: 'One' }, { id: 2, name: 'Two' }, { id: 3, name: 'Three' }]
const scopeFor = (selected, visible) => selectionScope(selected, channels, visible, 'id', 'name')

describe('selection across channel pages, filters and session tabs', () => {
  it('requires a scoped opt-in to affect hidden rows and revokes it on membership changes', () => {
    const ids = new Set([1, 2])
    const first = scopeFor(ids, channels.slice(0, 1))
    expect(first.shown).toEqual([1])
    expect(first.hiddenCount).toBe(1)
    expect(allowedSelection(ids, first, null).size).toBe(0)
    expect([...allowedSelection(ids, first, first.reviewKey)]).toEqual([1, 2])
    const second = scopeFor(ids, channels.slice(1))
    expect(allowedSelection(ids, second, first.reviewKey).size).toBe(0)
    const changed = new Set([1, 3])
    expect(allowedSelection(changed, scopeFor(changed, channels.slice(0, 1)), first.reviewKey).size).toBe(0)
    const visibleOnly = new Set(first.shown)
    expect([...allowedSelection(visibleOnly, scopeFor(visibleOnly, channels), null)]).toEqual([1])
    expect([...ids]).toEqual([1, 2])
  })

  it('cannot apply a missing item, even if it was previously selected', () => {
    const selected = new Set([1, 8])
    const scope = scopeFor(selected, channels)
    expect(scope.missing).toBe(true)
    expect(allowedSelection(selected, scope, scope.reviewKey).size).toBe(0)
    const html = renderToStaticMarkup(<BulkSelection subject="channels" scope={{ ...scope, targets: new Set() }} />)
    expect(html).toContain('Unavailable')
    expect(html).not.toContain('Include hidden items')
  })

  it('shows even an entirely hidden selection on an empty active sessions tab', () => {
    const ids = new Set(['a'])
    const items = [{ session_id: 'a', channel_name: 'Sports <1>' }]
    const scope = selectionScope(ids, items, [], 'session_id', 'channel_name')
    const html = renderToStaticMarkup(
      <BulkSelection subject="sessions" scope={{ ...scope, targets: allowedSelection(ids, scope, null) }} />
    )
    for (const label of ['1 selected', '0 visible', '1 hidden', 'Review selection', 'Sports &lt;1&gt;', 'Visible only', 'Clear selection']) {
      expect(html).toContain(label)
    }
    expect(renderToStaticMarkup(<BulkSelection scope={scopeFor(new Set(), channels)} />)).toBe('')
  })
})
