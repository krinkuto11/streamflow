import { useEffect, useState } from 'react'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { Button } from '@/components/ui/button.jsx'
import { automationAPI } from '@/services/api.js'
import { profileComparison } from '@/lib/profile-tools.js'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'

export function PlaylistPriority({ accounts, order, enabled, onChange }) {
  const mask = useNetworkText()
  const names = new Map(accounts.map(account => [account.id, mask(account.name)]))
  const ids = [...new Set([...(order || []), ...names.keys()])].filter(id => names.has(id))
  const move = (from, to) => {
    const updated = [...ids]
    updated.splice(to, 0, ...updated.splice(from, 1))
    onChange(updated)
  }
  return <ol className="divide-y rounded-md border bg-background" aria-label="Playlist priority rank">
    {ids.map((id, index) => <li key={id} className="flex items-center justify-between gap-2 p-2 text-sm">
      <span className="min-w-0 wrap-anywhere"><span className="text-muted-foreground">#{index + 1}</span> {names.get(id)} · ID {id}</span>
      <span className="flex shrink-0 gap-1">
        <Button type="button" variant="ghost" size="icon" className="size-11 md:size-8"
          aria-label={'Move account #' + id + ' up'} title="Move up"
          disabled={!enabled || index === 0} onClick={() => move(index, index - 1)}>
          <ArrowUp aria-hidden="true" className="size-4" />
        </Button>
        <Button type="button" variant="ghost" size="icon" className="size-11 md:size-8"
          aria-label={'Move account #' + id + ' down'} title="Move down"
          disabled={!enabled || index === ids.length - 1} onClick={() => move(index, index + 1)}>
          <ArrowDown aria-hidden="true" className="size-4" />
        </Button>
      </span>
    </li>)}
  </ol>
}

export function ComparisonCards({ rows, first, second }) {
  return <div className="space-y-3">
    {rows.map(row => <ResultCard key={row.path} title={row.label} status={row.changed ? 'Different' : 'Same'}
      reason={<span className="line-clamp-2">{row.left}{row.changed && ' → ' + row.right}</span>}
      summary="Profile values">
      <dl>
        <dt className="font-medium">{first.name} (#{first.id})</dt>
        <dd className="mb-2">{row.left}</dd>
        <dt className="font-medium">{second.name} (#{second.id})</dt>
        <dd>{row.right}</dd>
      </dl>
    </ResultCard>)}
  </div>
}

export function ProfileComparison({ profiles }) {
  const compact = useCompactView()
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const [differences, setDifferences] = useState(true)
  const a = profiles.find(p => String(p.id) === first)
  const b = profiles.find(p => String(p.id) === second)
  const rows = a && b && a !== b ? profileComparison(a, b, differences) : null

  function chooser(name, value, disabled, change) {
    return <label className="min-w-0 text-sm font-medium">{name}
      <select value={value} onChange={event => change(event.target.value)}
        className="mt-1 block h-11 w-full rounded-md border bg-background px-2 focus-visible:outline-ring md:h-10">
        <option value="">Select a profile</option>
        {profiles.map(item => <option key={item.id} value={item.id} disabled={String(item.id) === disabled}>
          {item.name} (#{item.id})
        </option>)}
      </select>
    </label>
  }

  return <details className="rounded-lg border bg-card p-4">
    <summary className="cursor-pointer font-semibold focus-visible:outline-ring max-md:min-h-11 max-md:py-2">Compare profiles</summary>
    {profiles.length < 2 ? <p className="mt-2 text-sm">Create or duplicate another profile to compare its settings.</p> : <>
      <div className="my-4 grid gap-3 sm:grid-cols-2">
        {chooser('First profile', first, second, setFirst)}
        {chooser('Second profile', second, first, setSecond)}
      </div>
      <label className="flex items-center gap-2 text-sm max-md:min-h-11">
        <input type="checkbox" checked={differences} onChange={event => setDifferences(event.target.checked)} />
        Only show differences
      </label>
      {rows && <div className="mt-3 md:max-h-[50vh] md:overflow-auto">
        <p className="mb-2 text-xs text-muted-foreground">Saved settings. Provider IDs and priority lists retain their order. Missing values may use a default.</p>
        {compact ? <ComparisonCards rows={rows} first={a} second={b} /> :
        <table className="w-full table-fixed text-left text-sm wrap-anywhere">
          <thead className="sticky top-0 bg-card"><tr>
            <th className="w-2/5 p-2">Setting</th>
            {[a, b].map(p => <th className="p-2" key={p.id}>{p.name} (#{p.id})</th>)}
          </tr></thead>
          <tbody>{rows.map(row => <tr key={row.path} className={row.changed ? 'border-t bg-primary/5' : 'border-t'}>
            <th scope="row" className="p-2 font-medium">{row.label}</th>
            <td className="p-2">{row.left}</td><td className="p-2">{row.right}</td>
          </tr>)}</tbody>
        </table>}
        {!rows.length && <p className="p-2 text-sm" role="status">No differences in saved settings.</p>}
      </div>}
    </>}
  </details>
}

export function AssignmentPreview({ channels }) {
  return <details className="min-w-0 flex-1">
    <summary className="cursor-pointer font-medium focus-visible:outline-ring max-md:min-h-11">Assigned channels ({channels.length})</summary>
    <p className="mt-2 text-xs text-muted-foreground">Current inventory, including disabled periods. Channel assignments override the same group assignment. Saving keeps these links in place.</p>
    <ul className="mt-2 max-h-60 divide-y overflow-auto text-sm">
      {channels.map(channel => <li key={channel.id} className="py-2 wrap-anywhere">
        <span className="font-medium">{channel.name} (#{channel.id})</span>
        <ul className="text-xs text-muted-foreground">
          {channel.assignments.map(item => <li key={item.kind + (item.period_id ?? '')}>
            {item.kind}{item.period_id && ' ' + item.name + ' (#' + item.period_id + ')'}
            {item.enabled === false && ' (disabled)'} · {item.source === 'channel' ? 'Channel' : 'Group #' + channel.group_id}
          </li>)}
        </ul>
      </li>)}
    </ul>
  </details>
}

export function ProfileImpact({ profileId }) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState(null)
  const creating = profileId === 'new'
  useEffect(() => {
    if (creating) return
    const controller = new AbortController()
    setResult(null)
    automationAPI.getProfileImpact(profileId, { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setResult(data)
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ failed: true })
    })
    return () => controller.abort()
  }, [profileId, creating, attempt])

  return <div className="flex items-start gap-3 rounded-lg border p-3 text-sm max-sm:flex-col">
    {creating ? <p>Assigned channels (0) · New profiles start without channel, group, period or EPG assignments.</p> : <>
      {result?.failed ? <p role="alert" className="flex-1 text-destructive">Channel assignments unavailable. Refresh before saving.</p>
        : result?.profile_id === profileId ? <AssignmentPreview channels={result.channels} />
          : <p role="status" className="flex-1">Checking channel assignments…</p>}
      <Button size="sm" variant="outline" type="button" className="max-md:min-h-11" onClick={() => setAttempt(n => n + 1)}
        disabled={!result}>Refresh</Button>
    </>}
  </div>
}
