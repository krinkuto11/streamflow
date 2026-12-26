import { useCallback, useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { api } from '@/services/api.js'
import { Button } from '@/components/ui/button.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { useTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import { issueNames, providerLabel, providerRequest, providerSeries, runLocation } from '@/lib/analytics.js'

const measures = { success_rate: 'Success rate', avg_wait_s: 'Average wait', retries: 'Retries', ...issueNames }
const selectClass = 'mt-1 h-11 w-full rounded-md border bg-background px-2 text-sm focus-visible:outline-ring md:h-10'
const format = (n, unit = '') => n == null ? '—' : n.toLocaleString() + unit
const unit = key => key === 'success_rate' ? '%' : key === 'avg_wait_s' ? ' s' : ''

function Summary({ data, days }) {
  const values = [
    ['Success', format(data.success_rate, '%')], ['Working / measured', data.working + ' / ' + data.measured],
    ['Skipped or unverified', data.unchecked],
    ...(days ? [['Days measured', data.measured_days + ' / ' + days]] : []),
    ['Failed', data.failed], ['Quality issues', data.quality],
    ['Average wait', format(data.avg_wait_s, ' s') + ' (' + data.wait_samples + ')'],
    ['Retries', format(data.retries) + ' (' + data.retry_samples + ')'],
    ...['silence', 'blank', 'freeze'].map(key => [
      issueNames[key], format(data[key]) + ' / ' + data[key + '_samples'],
    ]),
  ]
  return <section className={days ? 'rounded-lg border p-3' : ''} aria-label={days ? days + ' days' : 'Run totals'}>
    {days && <h4 className="mb-1 font-medium">{days} days</h4>}
    <dl className="divide-y text-sm tabular-nums">
      {values.map(([name, value]) => <div key={name} className="flex flex-wrap justify-between gap-1 py-1.5">
        <dt className="text-muted-foreground">{name}</dt><dd className="font-medium">{value}</dd>
      </div>)}
    </dl>
  </section>
}

export function DailyChart({ series, metric, maximum, selected, pick }) {
  return <div className={'grid gap-1 ' + (series.length === 30 ? 'grid-cols-5 sm:grid-cols-10' : 'grid-cols-4 sm:grid-cols-7')}
    role="group" aria-label={measures[metric] + ' by day'}>
    {series.map(({ day, value }) => {
      const label = day + ' · ' + measures[metric] + ' · ' + (value == null ? 'No data' : format(value, unit(metric)))
      return <button type="button" className="flex min-w-0 flex-1 flex-col items-center rounded border p-1 text-xs tabular-nums enabled:cursor-pointer enabled:hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-60 aria-pressed:border-primary aria-pressed:ring-1 aria-pressed:ring-primary"
        key={day} disabled={value == null} title={label} aria-label={label} aria-pressed={day === selected}
        onClick={() => pick(day === selected ? null : day)}>
        <span className="flex h-16 w-full max-w-10 items-end justify-center">
          {value == null ? '—' : <span className="w-full rounded-t-sm bg-primary"
            style={{ height: Math.max(2, 64 * value / maximum) }} />}
        </span>
        <span className="pt-1">{day.slice(-2)}</span>
      </button>
    })}
  </div>
}

function Runs({ report, issue, update, labels, date, compact }) {
  const pages = Math.ceil(report.matches / report.page_size)
  const section = useRef(null)
  useEffect(() => {
    if (date || report.page > 1) section.current?.focus()
  }, [date, report.page])
  return <section ref={section} tabIndex={-1} aria-label="Provider runs" className="scroll-mt-32 space-y-3 rounded-xl border p-4 focus-visible:ring-2 focus-visible:ring-ring max-md:p-3">
    <h3 className="font-semibold">Matching run and account pairs ({report.matches})</h3>
    <p className="text-sm text-muted-foreground">Open a saved run to inspect its streams. Raw results expire after seven days.</p>
    {!report.matches && <p role="status">No matching runs in this selection.</p>}
    <ul className={compact ? 'space-y-3' : 'divide-y text-sm'}>
      {report.runs.map(row => {
        const name = labels.get(String(row.provider_id))
        const location = runLocation(row.run_id, { provider_id: row.provider_id, category: issue })
        const title = row.day + ' · ' + name
        const reason = row.working + '/' + row.measured + ' working · ' + row.unchecked + ' unverified' +
          (issue ? ' · ' + issueNames[issue] + ' ' + format(row[issue]) : '')
        const action = row.retained ? <Link className="inline-flex min-h-10 items-center text-primary underline focus-visible:outline-ring"
            aria-label={'Run #' + row.run_id + ' · ' + name} to={location}>Run #{row.run_id}</Link>
            : <span className="text-muted-foreground">Run #{row.run_id} · Summary only</span>
        return <li key={row.day + '-' + row.run_id + '-' + row.provider_id}>
          {compact ? <ResultCard title={title} status={row.measured ? format(row.success_rate, '%') + ' success' : 'No measurements'}
            reason={reason} actions={action} summary="Run totals">
            <Summary data={row} />
          </ResultCard> : <div className="flex flex-wrap items-center justify-between gap-2 py-2">
            <div className="min-w-0 wrap-anywhere">
              <p className="font-medium">{title}</p>
              <p className="text-muted-foreground">{reason}</p>
            </div>
            {action}
          </div>}
        </li>
      })}
    </ul>
    {pages > 1 && <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
      <Button variant="outline" disabled={report.page <= 1} onClick={() => update({ page: report.page - 1 })}>Previous</Button>
      <span>Page {report.page} of {pages}</span>
      <Button variant="outline" disabled={report.page >= pages} onClick={() => update({ page: report.page + 1 })}>Next</Button>
    </div>}
  </section>
}

export function ProviderReport({ report, params, update }) {
  const compact = useCompactView()
  const mask = useNetworkText()
  const primary = params.get('provider_id') || ''
  const secondary = params.get('compare_id') || ''
  const issue = params.get('issue') || ''
  const date = params.get('date')
  const run = params.get('run_id')
  const metric = issue || (['avg_wait_s', 'retries'].includes(params.get('metric')) ? params.get('metric') : 'success_rate')
  const labels = new Map(report.providers.map(p => [String(p.id), mask(providerLabel(p))]))
  const selected = report.providers.filter(p => !primary || [primary, secondary].includes(String(p.id)))
  const accounts = selected.slice(0, primary ? 2 : 8).map(provider => ({
    ...provider, series: providerSeries(provider, report.from_day, report.days, metric),
  }))
  const max = metric === 'success_rate' ? 100 : Math.max(1, ...accounts.flatMap(p => p.series.map(d => d.value ?? 0)))
  function picker(name, key, value, disabled) {
    return <label className="min-w-0 text-sm font-medium">{name}
      <select className={selectClass} value={value} disabled={disabled}
        onChange={event => update({ [key]: event.target.value })}>
        <option value="">{key === 'provider_id' ? 'All accounts' : 'No comparison'}</option>
        {value && !labels.has(value) && <option value={value}>Account #{value} · No samples</option>}
        {Array.from(labels, ([id, label]) => <option key={id} value={id}
          disabled={key === 'compare_id' && id === primary}>{label}</option>)}
      </select>
    </label>
  }
  return <>
    <div className="grid gap-3 sm:grid-cols-3">
      {picker('Provider account', 'provider_id', primary, false)}
      {picker('Compare with', 'compare_id', secondary, !primary)}
      <label className="min-w-0 text-sm font-medium">Measure
        <select className={selectClass} value={metric} onChange={event => {
          const key = event.target.value
          update(Object.hasOwn(issueNames, key) ? { issue: key, metric: null } : { issue: null, metric: key })
        }}>
          {Object.entries(measures).map(([key, title]) => <option value={key} key={key}>{title}</option>)}
        </select>
      </label>
    </div>
    <div className="space-y-1 text-sm text-muted-foreground">
      {run && <p className="font-semibold text-foreground">Showing only run #{run} for both periods.</p>}
      <p>{report.from_day} – {report.to_day} UTC · Reports on {report.observed_days} of {report.days} days
        {report.unassigned > 0 && ' · ' + report.unassigned + ' rows excluded without a verified account ID'}</p>
      <p>Success is working divided by measured streams. Skipped and cached checks stay separate.
        Issues can overlap. Detector totals show findings / verified samples. Parentheses show sample sizes.</p>
      <p>Daily bars use the same scale. Select a day to filter the list of runs. A dash means no data.</p>
      {report.latest_unindexed && <p>Older runs can lack counters. <button className="cursor-pointer underline"
        onClick={() => update({ run_id: report.latest_unindexed })}>Inspect run #{report.latest_unindexed}</button></p>}
    </div>
    {!accounts.length && <p role="status" className="rounded-lg border p-4">No provider samples for this selection. Refresh after a Quality Check.</p>}
    {selected.length > accounts.length && <p className="text-sm">Showing the first {accounts.length} accounts. Select an account above to see another.</p>}
    <div className="grid gap-4 xl:grid-cols-2">
      {accounts.map(provider => {
        const id = String(provider.id)
        const point = provider.series.find(item => item.day === date)
        const totals = provider.periods[report.days]
        const action = !primary && <Button variant="outline" size="sm"
          onClick={() => update({ provider_id: id })}>Select account #{id}</Button>
        const details = <>
          <div className="grid gap-2 sm:grid-cols-2">
            {['7', '30'].map(days => <Summary key={days} days={days} data={provider.periods[days]} />)}
          </div>
          <p className="text-sm">{measures[metric]}{point && ' · ' + date + ' · ' + format(point.value, unit(metric))}</p>
          <DailyChart series={provider.series} metric={metric} maximum={max} selected={date}
            pick={day => update({ date: day, provider_id: primary || id })} />
        </>
        if (compact) return <ResultCard key={id} title={labels.get(id)}
          status={measures[metric] + ' · ' + format(totals[metric], unit(metric))}
          reason={report.days + ' days · ' + totals.working + '/' + totals.measured + ' working · ' +
            totals.failed + ' failed · ' + totals.quality + ' quality issues · ' + totals.unchecked + ' unverified'}
          actions={action} summary="Periods and daily chart">
          {details}
        </ResultCard>
        return <article className="min-w-0 space-y-3 rounded-xl border bg-card p-4" key={id}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="min-w-0 font-semibold wrap-anywhere">{labels.get(id)}</h3>
            {action}
          </div>
          {details}
        </article>
      })}
    </div>
    {(date || issue || run) && <div className="flex flex-wrap items-center gap-2 text-sm">
      {date && <Button variant="outline" onClick={() => update({ date: null })}>Clear day {date}</Button>}
      {run && <Button variant="outline" onClick={() => update({ run_id: null })}>Clear run #{run}</Button>}
      {issue && <Button variant="outline" onClick={() => update({ issue: null })}>Clear {issueNames[issue]} filter</Button>}
    </div>}
    <Runs report={report} issue={issue} update={update} labels={labels} date={date} compact={compact} />
  </>
}

export default function ProviderAnalytics({ params, update }) {
  const path = providerRequest(params)
  const load = useCallback(async signal => {
    const { data } = await api.get(path, { signal })
    if (!Array.isArray(data?.providers) || !Array.isArray(data.runs)) throw new Error('Invalid report')
    return data
  }, [path])
  const request = useTelemetryRequest(load)
  return <section aria-label="Provider performance" className="min-w-0 space-y-4 max-md:[&_button]:min-h-11">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-xl font-semibold">Provider performance</h2>
      <Button variant="outline" disabled={request.loading} onClick={request.retry}>
        <RefreshCw className="mr-2 size-4" aria-hidden="true" />Refresh providers
      </Button>
    </div>
    {request.failed ? <div role="alert" className="space-y-3 text-sm">
      <p>Could not load the last {params.get('days') || 7} days{params.get('date') && ' for ' + params.get('date')}.</p>
      <Button variant="outline" onClick={request.retry}>Try again</Button>{' '}
      <Button variant="outline" onClick={() => update({ tab: 'overview' })}>Reset filters</Button>
    </div> : request.data ? <ProviderReport report={request.data} params={params} update={update} />
      : <p role="status">Loading provider measurements…</p>}
  </section>
}
