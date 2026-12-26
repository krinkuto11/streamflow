import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button.jsx'
import { automationAPI } from '@/services/api.js'
import { profileComparison } from '@/lib/profile-tools.js'

export function ProfileComparison({ profiles }) {
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const [differences, setDifferences] = useState(true)
  const a = profiles.find(p => String(p.id) === first)
  const b = profiles.find(p => String(p.id) === second)
  const rows = a && b && a !== b ? profileComparison(a, b, differences) : null

  function chooser(name, value, disabled, change) {
    return <label className="min-w-0 text-sm font-medium">{name}
      <select value={value} onChange={event => change(event.target.value)}
        className="mt-1 block h-10 w-full rounded-md border bg-background px-2">
        <option value="">Select a profile</option>
        {profiles.map(item => <option key={item.id} value={item.id} disabled={String(item.id) === disabled}>
          {item.name} (#{item.id})
        </option>)}
      </select>
    </label>
  }

  return <details className="rounded-lg border bg-card p-4">
    <summary className="cursor-pointer font-semibold">Compare profiles</summary>
    {profiles.length < 2 ? <p className="mt-2 text-sm">Create or duplicate another profile to compare its settings.</p> : <>
      <div className="my-4 grid grid-cols-2 gap-3">
        {chooser('First profile', first, second, setFirst)}
        {chooser('Second profile', second, first, setSecond)}
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={differences} onChange={event => setDifferences(event.target.checked)} />
        Only show differences
      </label>
      {rows && <div className="mt-3 max-h-[50vh] overflow-auto">
        <p className="mb-2 text-xs text-muted-foreground">Saved settings. Provider IDs and priority lists retain their order. Missing values may use a default.</p>
        <table className="w-full table-fixed text-left text-sm wrap-anywhere">
          <thead className="sticky top-0 bg-card"><tr>
            <th className="w-2/5 p-2">Setting</th>
            {[a, b].map(p => <th className="p-2" key={p.id}>{p.name} (#{p.id})</th>)}
          </tr></thead>
          <tbody>{rows.map(row => <tr key={row.path} className={row.changed ? 'border-t bg-primary/5' : 'border-t'}>
            <th scope="row" className="p-2 font-medium">{row.label}</th>
            <td className="p-2">{row.left}</td><td className="p-2">{row.right}</td>
          </tr>)}</tbody>
        </table>
        {!rows.length && <p className="p-2 text-sm" role="status">No differences in saved settings.</p>}
      </div>}
    </>}
  </details>
}

export function AssignmentPreview({ channels }) {
  return <details className="min-w-0 flex-1">
    <summary className="cursor-pointer font-medium">Assigned channels ({channels.length})</summary>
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

  return <div className="flex items-start gap-3 rounded-lg border p-3 text-sm">
    {creating ? <p>Assigned channels (0) · New profiles start without channel, group, period or EPG assignments.</p> : <>
      {result?.failed ? <p role="alert" className="flex-1 text-destructive">Channel assignments unavailable. Refresh before saving.</p>
        : result?.profile_id === profileId ? <AssignmentPreview channels={result.channels} />
          : <p role="status" className="flex-1">Checking channel assignments…</p>}
      <Button size="sm" variant="outline" type="button" onClick={() => setAttempt(n => n + 1)}
        disabled={!result}>Refresh</Button>
    </>}
  </div>
}
