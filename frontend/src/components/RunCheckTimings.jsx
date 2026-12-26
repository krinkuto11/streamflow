import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'

const phases = {
  queue_s: 'Queued before worker start',
  wait_s: 'Waiting for capacity',
  analysis_s: 'Analysis and recheck',
  preempted_s: 'Interrupted analysis',
}

const reasons = {
  checking_capacity: 'Other checks on this account',
  global_worker_limit: 'Global worker limit',
  active_viewers: 'Active viewers',
  shadow_watchers: 'Shadow watchers',
  provider_capacity: 'Occupied provider slots',
  viewer_preempted: 'Yielded to a viewer',
  provider_usage_unavailable: 'Provider usage unavailable',
  provider_profile_not_allowed: 'Profile restricted',
  provider_permissions_unverified: 'Permissions unverified',
}

function seconds(value) {
  return Number.isFinite(value) ? `${value.toFixed(2)} s` : '—'
}

function DistributionTable({ rows }) {
  const compact = useCompactView()
  if (!rows.length) return null
  if (compact) return <ul className="space-y-3">
    {rows.map(([label, stats]) => <li key={label}>
      <ResultCard title={label} status={stats.count + (stats.count === 1 ? ' sample' : ' samples')}
        reason={'P95 ' + seconds(stats.p95)} summary="Timing details">
        <dl className="grid grid-cols-2 gap-2 tabular-nums">
          <div><dt className="text-muted-foreground">Median</dt><dd>{seconds(stats.median)}</dd></div>
          <div><dt className="text-muted-foreground">Max</dt><dd>{seconds(stats.max)}</dd></div>
        </dl>
      </ResultCard>
    </li>)}
  </ul>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-right tabular-nums text-xs">
        <thead>
          <tr className="text-muted-foreground">
            <th className="text-left">Measure</th><th>Samples</th><th>Median</th><th>P95</th><th>Max</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, stats]) => (
            <tr key={label} className="border-t">
              <th className="py-2 text-left font-medium">{label}</th>
              <td>{stats.count}</td>
              {[stats.median, stats.p95, stats.max].map((value, i) => (
                <td key={i} className="whitespace-nowrap pl-3">{seconds(value)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function RunCheckTimings({ timings }) {
  if (!timings?.phases) return null
  const { counts = {}, wait_reasons_s = {}, wait_by_account = {}, longest_waits = [] } = timings
  const coverage = [
    ['Planned', 'planned_streams_count'], ['Retained', 'retained_streams_count'],
  ].filter(([, field]) => counts.channels && counts[field + '_channels'] === counts.channels)
  const rows = Object.entries(phases).filter(([key]) => timings.phases[key])
    .map(([key, label]) => [label, timings.phases[key]])
  return (
    <details className="mb-4 min-w-0 rounded-lg border p-2 text-sm wrap-anywhere md:mx-5 md:p-3">
      <summary className="min-h-11 cursor-pointer font-medium focus-visible:outline-2 focus-visible:outline-ring md:min-h-0">
        Quality check timings · {counts.measured ?? 0} measured · {counts.skipped ?? 0} skipped
        {timings.phases.wait_s && ` · P95 wait ${seconds(timings.phases.wait_s.p95)}`}
      </summary>
      <div className="mt-3 space-y-3">
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
          {coverage.map(([label, field]) => <span key={field}>{label} {counts[field]}</span>)}
          {Number.isInteger(counts.peak_per_channel) && <span>Peak probes in one channel {counts.peak_per_channel}</span>}
          <span>Retries {counts.retries ?? 0}</span>
          <span>Viewer interruptions {counts.preemptions ?? 0}</span>
        </div>
        <DistributionTable rows={rows} />
        {Object.keys(wait_reasons_s).length > 0 && (
          <section>
            <h4 className="text-xs font-semibold">Cumulative waiting by reason</h4>
            <ul className="text-xs">
              {Object.entries(wait_reasons_s).map(([key, value]) => (
                <li className="flex justify-between gap-2" key={key}>
                  <span>{reasons[key] || 'Other'}</span><span>{seconds(value)}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
        <DistributionTable rows={Object.entries(wait_by_account).map(([id, stats]) => [`Provider #${id} wait`, stats])} />
        {longest_waits.length > 0 && (
          <p className="text-xs">Longest wait per channel · {longest_waits.map(row =>
            `#${row.channel_id} (${seconds(row.seconds)})`).join(' · ')}</p>
        )}
        <p className="text-xs text-muted-foreground">
          Includes measured streams filtered out by ranking. Cached measurements are excluded.
          P95 is the 95th percentile. Waits can overlap and do not add up to elapsed run time.
        </p>
      </div>
    </details>
  )
}
