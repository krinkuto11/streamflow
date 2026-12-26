import { useCallback } from 'react'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { ChannelDetailsLink } from '@/components/channel-details/ChannelDetailsLink.jsx'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Button } from '@/components/ui/button.jsx'
import { useTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { getQualityReasonDisplay } from '@/lib/quality-reason-display.js'
import { comparisonParams, pinnedComparisonChanges } from '@/lib/changelog-filters.js'
import { changelogAPI } from '@/services/api.js'

const categories = {
  working: 'Working', failed: 'Failed', quality: 'Quality issues', problem: 'Any problem',
  silence: 'Silence', blank: 'Black screen', freeze: 'Frozen picture', unchecked: 'Unverified',
  unchecked_silence: 'Silence unverified', unchecked_blank: 'Black screen unverified',
  unchecked_freeze: 'Frozen picture unverified',
}
const changes = {
  new: 'New problems', ongoing: 'Ongoing problems', recovered: 'Recovered', unchanged: 'Working in both',
  missing: 'Missing evidence', profile_changed: 'Profile changed', no_baseline: 'No baseline',
  top_changed: 'Top source changed', last_working_lost: 'Last working source lost',
}
const types = { automation_run: 'Full Check', batch_stream_check: 'Queue check', single_channel_check: 'Single channel' }
const fieldClass = 'mt-1 min-h-11 w-full min-w-0 rounded-md border bg-background px-2 text-base text-foreground focus-visible:outline-2 focus-visible:outline-ring md:text-sm'
const labelClass = 'block min-w-0 text-xs font-medium text-muted-foreground'

function runLabel(run) {
  const warning = run.outcome && run.outcome !== 'completed' ? ' · ' + run.outcome.replaceAll('_', ' ') : ''
  return '#' + run.id + ' · ' + (types[run.type] || 'Check') + ' · ' + new Date(run.timestamp).toLocaleString() + warning
}

function Choice({ label, value, options, onChange, empty }) {
  const entries = Array.isArray(options) ? options : Object.entries(options)
  return <label className={labelClass}>{label}
    <select value={value || ''} className={fieldClass} onChange={event => onChange(event.target.value)}>
      <option value="">{empty}</option>
      {value && !entries.some(([id]) => String(id) === value) && <option value={value}>#{value}</option>}
      {entries.map(([id, name]) => <option value={id} key={id}>{name}</option>)}
    </select>
  </label>
}

function Filters({ data, query, update }) {
  const mask = useNetworkText()
  const range = query.scope === 'range'
  const recent = data?.recent || []
  const runs = recent.map(run => [run.id, runLabel(run)])
  const earlier = recent.filter(run => run.type === 'automation_run'
    && (!run.outcome || run.outcome === 'completed') && data?.run
    && (run.timestamp < data.run.timestamp || (run.timestamp === data.run.timestamp && run.id < data.run.id)))
    .map(run => [run.id, runLabel(run)])
  const filters = { provider: 'Provider', channel: 'Channel', profile: 'Profile' }
  return <div className="min-w-0 space-y-4 rounded-lg border p-4">
    <div className="grid min-w-0 gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Choice label="Checks to show" value={query.scope} options={{ range: 'All Full Checks in range' }}
        empty="One check" onChange={scope => update({ scope })} />
      <Choice label="Date range" value={query.from || query.to ? '' : query.days}
        options={{ 1: 'Last 24 hours', 7: 'Last 7 days' }}
        empty={query.from || query.to ? 'Custom dates' : 'Select dates below'}
        onChange={days => update({ days: days || 7, from: null, to: null })} />
      {['from', 'to'].map(key => <label key={key} className={labelClass}>
        {key === 'from' ? 'From (UTC)' : 'Through (UTC)'}
        <input type="date" className={fieldClass} value={query[key] || ''}
          onChange={event => update({ [key]: event.target.value })} />
      </label>)}
      {!range && <>
        <div className="min-w-0 sm:col-span-2">
          <Choice label="Recent checks" value={query.run_id} options={runs} empty="Latest completed Full Check"
            onChange={run_id => update({ run_id })} />
        </div>
        <form className="flex items-end gap-2" key={query.run_id || 'latest'} onSubmit={event => {
          event.preventDefault()
          update({ run_id: new FormData(event.currentTarget).get('id') })
        }}>
          <label className={labelClass}>Run ID
            <input name="id" className={fieldClass} type="number" min="1" defaultValue={query.run_id || ''} placeholder="Latest" />
          </label>
          <Button type="submit" className="min-h-11" variant="outline">Open</Button>
        </form>
        <Choice label="Compare with" empty="Last comparable Full Check" options={earlier}
          value={query.baseline_id} onChange={baseline_id => update({ baseline_id })} />
      </>}
      {Object.entries(filters).map(([field, label]) => {
        const name = field + '_id'
        const options = Object.fromEntries((data?.options[field] || []).map(({ id, name }) => [
          id ?? 'unknown', id == null ? 'Unknown ID' : (name ? mask(name) + ' · ' : '') + '#' + id,
        ]))
        return <Choice key={field} label={label} options={options} value={query[name]}
          empty={'All ' + field + 's'} onChange={value => update({ [name]: value })} />
      })}
      <Choice label="Result or issue" value={query.category} options={categories} empty="All results"
        onChange={category => update({ category })} />
    </div>
    <div className="flex flex-wrap items-end justify-between gap-3">
      <Choice label="Change" value={query.change} options={changes} empty="All changes"
        onChange={change => update({ change })} />
      <Button variant="outline" className="min-h-11" onClick={() => update({
        scope: null, days: 7, from: null, to: null, change: null, category: null,
        provider_id: null, profile_id: null, channel_id: null,
      })}>Reset comparison</Button>
    </div>
  </div>
}

function Measurement({ row, label }) {
  if (!row) return <div className="text-sm text-muted-foreground">{label} · No recorded assignment</div>
  return <div className="min-w-0 space-y-1 wrap-anywhere text-sm">
    <div className="text-xs font-medium text-muted-foreground">{label} · {row.rank == null ? 'No rank'
      : (row.rank_source === 'selection' ? 'Selected #' : 'Report #') + row.rank}</div>
    <div className="flex flex-wrap gap-1">
      {row.outcomes.map(tag => <Badge key={tag} variant="outline">{categories[tag]}</Badge>)}
    </div>
    {row.reason && <p><NetworkText>{row.reason.replaceAll('_', ' ')}</NetworkText></p>}
    <p className="text-xs text-muted-foreground">
      <NetworkText>{row.provider || 'Provider'}</NetworkText> #{row.provider_id ?? '?'} · {' '}
      <NetworkText>{row.profile || 'Profile'}</NetworkText> #{row.profile_id ?? '?'}
    </p>
    {row.measured && <p className="text-xs">{[row.resolution, row.fps, row.bitrate].filter(Boolean).join(' · ')}</p>}
    {row.timestamp && <time className="text-xs" dateTime={row.timestamp}>{new Date(row.timestamp).toLocaleString()}</time>}
    {!!row.unverified.length && <p className="text-xs text-muted-foreground">
      Unverified · {row.unverified.map(tag => categories[tag]).join(', ')}
    </p>}
  </div>
}

function currentReason(row) {
  if (!row) return 'No recorded assignment in the current check'
  return getQualityReasonDisplay({ reason_detail: row.reason })?.text ||
    row.outcomes.map(tag => categories[tag]).filter(Boolean).join(' · ') ||
    (row.measured ? 'Measured' : 'No recorded measurement')
}

function Result({ item, range, update, compact }) {
  const source = item.current || item.previous
  const channel = <ChannelDetailsLink channelId={item.channel_id} runId={source.run_id}
    className="min-h-11 font-semibold md:min-h-0">
    <NetworkText interactive={false}>{source.channel || 'Channel'}</NetworkText> #{item.channel_id ?? '?'}
  </ChannelDetailsLink>
  const stream = <p className="text-sm"><NetworkText>{source.stream || 'Stream'}</NetworkText> #{item.stream_id ?? '?'}</p>
  const badges = <div className="flex flex-wrap gap-1">
    <Badge variant={item.change === 'new' ? 'destructive' : 'secondary'}>{changes[item.change]}</Badge>
    {item.profile_changed && item.change !== 'profile_changed' && <Badge variant="outline">Profile changed</Badge>}
    {item.top_changed && <Badge variant="outline">Top source #{item.previous_top_id} → #{item.stream_id}</Badge>}
    {item.last_working_lost && <Badge variant="destructive">Last working source lost</Badge>}
  </div>
  const action = range && <Button variant="outline" className="min-h-11" onClick={() => update({ run_id: item.run_id })}>
    Open check #{item.run_id}
  </Button>
  const measurements = <>
    <Measurement row={item.previous} label={item.baseline_id ? 'Earlier #' + item.baseline_id : 'No baseline'} />
    <Measurement row={item.current} label={'Current #' + item.run_id} />
  </>
  if (compact) return <li>
    <ResultCard title={channel} status={badges} actions={action} summary="Compare measurements"
      reason={<>{stream}<p><NetworkText>{currentReason(item.current)}</NetworkText></p></>}>
      {measurements}
    </ResultCard>
  </li>
  return <li className="grid min-w-0 gap-3 py-4 md:grid-cols-[1.2fr_1fr_1fr]">
    <div className="min-w-0 space-y-1.5 wrap-anywhere">{channel}{stream}{badges}{action}</div>
    {measurements}
  </li>
}

export function ComparisonResults({ data, query, update }) {
  const range = query.scope === 'range'
  const compact = useCompactView()
  const pages = Math.ceil(data.matches / data.page_size)
  return <div className="min-w-0 space-y-4">
    <div className="space-y-1">
      <h2 className="text-lg font-semibold wrap-anywhere">{range ? data.run_count + ' Full Checks' :
        data.run ? runLabel(data.run) : 'No completed Full Check in this range'}</h2>
      <p className="text-sm text-muted-foreground">{range
        ? data.compared + ' with an earlier comparable check'
        : data.baseline ? 'Compared with ' + runLabel(data.baseline) : 'No comparable baseline for this check.'}</p>
      <details className="text-sm text-muted-foreground">
        <summary className="min-h-11 cursor-pointer py-3 focus-visible:outline-2 focus-visible:outline-ring md:min-h-0 md:py-0">How comparisons work</summary>
        <p className="max-w-prose py-2">We compare completed Full Checks for the same periods with measured channels in common.
          Older reports without period IDs need the same measured channels. Channel and stream IDs identify each assignment.
          A changed profile, a skipped check or a missing measurement cannot prove recovery.
          Report rank reflects the saved list. Selected rank uses the recorded source order.
          Top changes and last working source losses count channels once.</p>
      </details>
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
      {Object.entries(changes).map(([key, label]) =>
        <Button key={key} variant={query.change === key ? 'default' : 'outline'} aria-pressed={query.change === key}
          className="h-auto min-h-14 flex-col gap-1 whitespace-normal p-2 text-center"
          onClick={() => update({ change: query.change === key ? null : key })}>
          <span className="font-semibold tabular-nums">{data.counts[key]}</span>
          <span className="text-xs">{label}</span>
        </Button>)}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p role="status" className="font-medium">{data.matches} matching {data.matches === 1 ? 'assignment' : 'assignments'}
        {query.category && ' · ' + categories[query.category]}{query.change && ' · ' + changes[query.change]}</p>
      {query.change && <Button variant="outline" className="min-h-11" onClick={() => update({ change: null })}>All changes</Button>}
    </div>
    {data.items.length ? <ul className={compact ? 'space-y-3' : 'divide-y border-y'}>
      {data.items.map((row, i) => <Result key={[row.run_id, row.channel_id, row.stream_id, i].join('-')}
        item={row} range={range} update={update} compact={compact} />)}
    </ul> : <p className="text-sm text-muted-foreground">No assignments match these filters.</p>}
    {(pages > 1 || data.page > 1) && <div className="flex flex-wrap items-center justify-end gap-2">
      <span className="text-sm tabular-nums">Page {data.page} of {Math.max(pages, 1)}</span>
      <Button variant="outline" className="min-h-11" disabled={data.page <= 1} onClick={() => update({ result_page: data.page - 1 })}>Previous</Button>
      <Button variant="outline" className="min-h-11" disabled={data.page >= pages} onClick={() => update({ result_page: data.page + 1 })}>Next</Button>
    </div>}
  </div>
}

export function RunComparison({ params, update, close }) {
  const load = useCallback(async signal => {
    try {
      const { data } = await changelogAPI.compare(comparisonParams(params), { signal })
      if (!Array.isArray(data?.items)) throw new Error('Invalid comparison')
      return data
    } catch (error) {
      if ([400, 404, 409, 422].includes(error.response?.status)) return { error: error.response.data?.error || 'Check unavailable' }
      throw error
    }
  }, [params])
  const { data, loading, failed, retry } = useTelemetryRequest(load)
  const query = comparisonParams(params)
  function change(values) {
    // Pin the loaded check before changing a result filter, even if a newer
    // run completes between pages.
    update(pinnedComparisonChanges(query, data?.run, values))
  }
  return <div className="min-w-0 space-y-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-2xl font-bold tracking-tight">Changelog · Check results</h1>
      <Button variant="outline" className="min-h-11" onClick={close}><ArrowLeft className="mr-2 size-4" />Activity history</Button>
    </div>
    <Filters data={data?.error ? null : data} query={query} update={change} />
    {loading ? <p role="status">Loading saved checks…</p> : failed || data?.error ?
      <div className="flex flex-wrap items-center gap-3" role="alert">
        <span className="wrap-anywhere"><NetworkText>{data?.error || 'Could not load saved checks.'}</NetworkText></span>
        <Button variant="outline" className="min-h-11" onClick={retry}><RefreshCw aria-hidden="true" className="mr-2 size-4" />Try again</Button>
      </div> : data && <ComparisonResults data={data} query={query} update={change} />}
  </div>
}
