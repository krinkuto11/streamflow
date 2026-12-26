import { useEffect, useMemo, useState } from 'react'
import { Button } from '@/components/ui/button.jsx'

// Keep checkbox state separate from the IDs that a batch operation may submit.
export function selectionScope(selected, items, visible, idKey, nameKey) {
  if (!selected.size) return { entries: [], shown: [], hiddenCount: 0, missing: false, reviewKey: null }
  const visibleIds = new Set(visible.map(item => item[idKey]))
  const selectedItems = new Map()
  for (const item of items) {
    if (selected.has(item[idKey])) selectedItems.set(item[idKey], item[nameKey])
  }
  const entries = Array.from(selected, id => ({
    id,
    name: selectedItems.get(id) || 'Unnamed',
    visible: visibleIds.has(id),
    missing: !selectedItems.has(id),
  }))
  const shown = entries.filter(entry => entry.visible && !entry.missing).map(entry => entry.id)
  const hiddenCount = entries.length - shown.length
  return {
    entries,
    shown,
    hiddenCount,
    missing: entries.some(entry => entry.missing),
    // Permission to include hidden rows applies to exactly this selection and visibility.
    reviewKey: hiddenCount ? JSON.stringify(entries) : null,
  }
}

export function allowedSelection(selected, scope, approved) {
  if (scope.missing || (scope.hiddenCount && approved !== scope.reviewKey)) return new Set()
  return selected
}

export function useSelectionScope(selected, setSelected, items, visible, idKey, nameKey) {
  const scope = useMemo(() => selectionScope(selected, items, visible, idKey, nameKey),
    [selected, items, visible, idKey, nameKey])
  const [approved, setApproved] = useState(null)
  useEffect(() => setApproved(null), [scope.reviewKey])
  return {
    ...scope,
    targets: allowedSelection(selected, scope, approved),
    includeAll: () => setApproved(scope.reviewKey),
    visibleOnly: () => setSelected(new Set(scope.shown)),
    clear: () => setSelected(new Set()),
  }
}

export function SelectionList({ entries }) {
  return (
    <ul className="max-h-44 overflow-y-auto rounded-md border p-2 text-sm">
      {entries.map(({ id, name, visible, missing }) => (
        <li key={id} className="flex flex-wrap justify-between gap-2 py-1">
          <span className="min-w-0 wrap-anywhere">{name} <span className="text-muted-foreground">#{id}</span></span>
          {(missing || !visible) && <span className="font-medium">{missing ? 'Unavailable' : 'Hidden'}</span>}
        </li>
      ))}
    </ul>
  )
}

export function BulkSelection({ scope, subject, children }) {
  const { entries, shown, hiddenCount, targets, missing } = scope
  if (!entries.length) return null
  return (
    <div role="group" className="space-y-2 rounded-lg border bg-card p-3" aria-label={`Selected ${subject}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span role="status" className="mr-auto text-sm font-medium">
          {entries.length} selected · {shown.length} visible · {hiddenCount} hidden
        </span>
        {hiddenCount > 0 && <Button variant="outline" size="sm" onClick={scope.visibleOnly}>Visible only</Button>}
        <Button variant="ghost" size="sm" onClick={scope.clear}>Clear selection</Button>
      </div>
      {hiddenCount > 0 && (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          {missing ? 'Some selections are unavailable. Keep only visible items or clear the selection.'
            : targets.size ? `Actions include all ${entries.length} selected ${subject}, including hidden items.`
              : 'Before bulk actions, review hidden items or choose visible only.'}
        </p>
      )}
      <details className="space-y-2">
        <summary className="w-fit cursor-pointer text-sm font-medium text-primary">Review selection</summary>
        <SelectionList entries={entries} />
        {hiddenCount > 0 && !missing && !targets.size && (
          <Button size="sm" variant="outline" onClick={scope.includeAll}>
            Include hidden items ({hiddenCount})
          </Button>
        )}
      </details>
      {children}
    </div>
  )
}
