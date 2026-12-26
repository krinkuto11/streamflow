import { useState } from 'react'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { Input } from '@/components/ui/input.jsx'
import { ChannelPagination } from './ChannelPagination.jsx'

const labels = { added: 'New', changed: 'Changed', deleted: 'Deleted', unchanged: 'Unchanged' }
const pageSize = 20

function Rule({ item, providers, label }) {
  const scope = item.m3u_accounts?.length
    ? item.m3u_accounts.map(id => '#' + id + ' ' + (providers[id] || '(unknown)')).join(', ')
    : 'All M3U accounts'
  return <div className="min-w-0 space-y-1">
    <p className="text-xs text-muted-foreground">{label} · Priority {item.priority} · <NetworkText>{scope}</NetworkText></p>
    <code className="block whitespace-pre-wrap [overflow-wrap:anywhere]"><NetworkText>{item.pattern}</NetworkText></code>
  </div>
}

function ChannelInfo({ label, item }) {
  return item && <p>{label} · <NetworkText>{item.name || '(unnamed)'}</NetworkText>
    {' · '}{item.enabled ? 'Enabled' : 'Disabled'} · TVG-ID {item.match_by_tvg_id ? 'on' : 'off'}</p>
}

function ChannelDiff({ channel, providers }) {
  const [open, setOpen] = useState(false)
  const { status, id, before, after, rules } = channel
  return <details onToggle={event => setOpen(event.currentTarget.open)} className="min-w-0 py-2 [overflow-wrap:anywhere]">
    <summary className="cursor-pointer rounded-sm py-1 focus-visible:outline">
      <strong className={status === 'deleted' ? 'text-destructive' : ''}>{labels[status]}</strong>
      {' · #' + id + ' '}<NetworkText interactive={false}>{(after || before).name || '(unnamed)'}</NetworkText>
      <span className="text-muted-foreground"> · {rules.filter(rule => rule.status !== 'unchanged').length} rule changes</span>
    </summary>
    {open && <div className="mt-1 space-y-2 rounded-md bg-muted/50 p-3">
      <ChannelInfo label="Before" item={before} />
      <ChannelInfo label="After" item={after} />
      {rules.map(({ status, before, after, previous_position, position }, index) => <div key={index} className="space-y-2 border-t pt-2">
        <strong className="text-xs">{labels[status]}</strong>
        {position && <p>Order within this priority · {previous_position} → {position}</p>}
        <div className="grid gap-3 sm:grid-cols-2">
          {before && status !== 'unchanged' && <Rule item={before} providers={providers} label="Before" />}
          {after && <Rule item={after} providers={providers} label={status === 'unchanged' ? 'Both' : 'After'} />}
        </div>
      </div>)}
    </div>}
  </details>
}

function Changes({ review }) {
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const target = query.trim().toLowerCase()
  const rows = review.channels.filter(({ status, id, before, after }) =>
    (filter === 'all' || filter === status) &&
    [id, before?.name, after?.name].some(value => value?.toLowerCase().includes(target)))
  const total = Math.ceil(rows.length / pageSize)
  return <section className="min-w-0 space-y-2" aria-label="Channel changes">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      {Object.entries(labels).map(([key, label]) => <div key={key} className="rounded-md border p-2">
        <p className="font-medium">{label}</p>
        <p>{review.counts[key] || 0} channels</p>
        <p className="text-xs text-muted-foreground">{review.rule_counts[key] || 0} rules</p>
      </div>)}
    </div>
    <div className="flex flex-wrap gap-2">
      <Input type="search" className="min-w-36 flex-1" aria-label="Find reviewed channel"
        placeholder="Channel name or ID" value={query} onChange={event => { setQuery(event.target.value); setPage(1) }} />
      <select className="rounded-md border bg-background px-2 py-1" aria-label="Channel change type"
        value={filter} onChange={event => { setFilter(event.target.value); setPage(1) }}>
        <option value="all">All reviewed channels</option>
        {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
    </div>
    <p className="text-xs text-muted-foreground">Filters only change this view. The import applies to the whole file.</p>
    <div className="divide-y">
      {rows.slice((page - 1) * pageSize, page * pageSize).map(channel =>
        <ChannelDiff key={channel.id} channel={channel} providers={review.providers} />)}
      {!rows.length && <p className="py-2">No matching channels.</p>}
    </div>
    <ChannelPagination page={page} totalPages={total} onPageChange={setPage} label="Review pages" />
  </section>
}

function IdentityChecks({ conflicts, confirmed, onConfirm }) {
  if (!conflicts.length) return null
  return <section aria-label="Identity checks" className="space-y-2 rounded-md border border-amber-500 p-3">
    <h3 className="font-semibold">Check {conflicts.length} identities</h3>
    <p>StreamFlow keeps the IDs in the file. Verify each one against Dispatcharr before accepting its current name.</p>
    {conflicts.some(row => row.reason === 'unknown') &&
      <p role="alert" className="font-medium text-destructive">Unknown IDs block the import. Correct the file and select it again.</p>}
    {conflicts.map(item => {
      const [type, id] = item.key.split(':')
      return <div key={item.key} className="space-y-1 border-t pt-2 [overflow-wrap:anywhere]">
        <strong>{type === 'provider' ? 'M3U account' : 'Channel'} #{id}</strong>
        <p>File · <NetworkText>{item.previous || 'Name missing'}</NetworkText>
          {' → Dispatcharr · '}<NetworkText>{item.current || 'Unknown ID'}</NetworkText></p>
        {item.reason === 'uuid' && <p className="font-medium">The channel UUID differs or could not be verified.</p>}
        {item.reason === 'provider_changed' && <p className="font-medium">The Dispatcharr address or account creation record changed.</p>}
        {type === 'provider' && <p className="text-xs">Used by channels #{item.channels.join(', #')}</p>}
        {item.reason !== 'unknown' && <label className="flex cursor-pointer items-start gap-2 py-1">
          <input type="checkbox" className="mt-0.5 size-4 shrink-0" checked={confirmed.includes(item.key)}
            onChange={e => onConfirm(e.target.checked ? [...confirmed, item.key] : confirmed.filter(k => k !== item.key))} />
          I verified this {type} ID #{id} in Dispatcharr.
        </label>}
      </div>
    })}
  </section>
}

export function RegexReview({ review, confirmed, onConfirm, replace, onReplace }) {
  const { before, after } = review.global_settings
  return <div className="min-w-0 space-y-4 text-sm">
    <IdentityChecks conflicts={review.conflicts} confirmed={confirmed} onConfirm={onConfirm} />
    {Object.entries({ case_sensitive: 'Case-sensitive matching', require_exact_match: 'Require exact match' })
      .map(([key, label]) => before[key] !== after[key] && <p key={key} className="font-medium">
        Global change · {label} · {before[key] ? 'On → Off' : 'Off → On'}
      </p>)}
    <Changes review={review} />
    {review.mode === 'replace' && <label className="flex items-start gap-2 rounded-md border border-destructive p-3">
      <input type="checkbox" className="mt-0.5 size-4 shrink-0" checked={replace} onChange={e => onReplace(e.target.checked)} />
      <span>I confirm full replacement, including deletion of {review.counts.deleted || 0} channel configurations.
        In total, {review.rule_counts.deleted || 0} rules will be deleted.</span>
    </label>}
  </div>
}
