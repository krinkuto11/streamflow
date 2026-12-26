import { Link } from 'react-router-dom'
import { ArrowUpRight, RefreshCw } from 'lucide-react'
import { ChannelDetailsLink } from '@/components/channel-details/ChannelDetailsLink.jsx'
import { Button } from '@/components/ui/button.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { useTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import { runLocation } from '@/lib/analytics.js'
import { api } from '@/services/api.js'

const topics = {
  capacity: {
    title: 'Capacity waits', to: '/stream-checker#provider_wait_timeout', label: 'Provider Wait Timeout',
    review: 'Check the account and profile limits before changing the wait timeout. Stagger competing checks if possible.',
    missing: 'A completed Full Check needs enough recorded waits and their causes.',
  },
  failed: {
    title: 'Repeated provider failures', to: '/settings#profiles/provider-overrides-title', label: 'Provider Overrides',
    review: 'Check whether failures cluster on one account or affect several. Verify service availability before changing retries.',
    missing: 'Compare more completed checks with verified account IDs.',
  },
  blank: {
    title: 'Frequent black screens', to: '/settings#profiles/blank_check_enabled', label: 'Check streams for blank screens',
    review: 'Inspect the affected channels and event times. Event feeds can be black before coverage begins.',
    missing: 'Only completed black screen tests count. A disabled or incomplete test leaves a gap.',
  },
  duration: {
    title: 'Long Full Checks', to: '/stream-checker#ffmpeg_duration', label: 'FFmpeg Duration',
    review: 'Compare channel counts and capacity waits before shortening probes. Shorter samples can miss video and audio problems.',
    missing: 'A completed Full Check needs a recorded duration and measured streams.',
  },
  schedules: {
    title: 'Overlapping schedules', to: '/settings#periods', label: 'Automation periods',
    review: 'Compare the affected periods. Stagger their start times if running them together was unintended.',
    missing: 'No usable scheduler snapshots or overlap records. A manual run cannot establish the schedule.',
  },
  backup: {
    title: 'Channels without a backup', to: '/settings#profiles/configure-stream_matching', label: 'Stream Matching',
    review: 'Check the current assignments and matching rules. Look for an independent second source and review any profile limits.',
    missing: 'The final order and enough verified results are required. Cached or skipped alternatives remain unverified.',
  },
}
const outcomes = {
  review: { label: 'Review', style: 'border-amber-500/60 bg-amber-500/10' },
  insufficient: { label: 'Insufficient data', style: 'border-dashed text-muted-foreground' },
  clear: { label: 'Below threshold', style: 'border-emerald-500/50 bg-emerald-500/10' },
}
const capacityTopics = {
  global: {
    to: '/stream-checker#global_limit', label: 'Global Concurrent Limit',
    review: 'Review the global concurrent limit against available CPU and provider capacity before changing it.',
  },
  checker: {
    to: '/settings#periods', label: 'Automation periods',
    review: 'Other checks were using the available account slots. Review competing schedules and spread out checks where possible. Raising the provider timeout does not add slots.',
  },
}
const backupReasons = {
  single: 'One source selected', failed_alternatives: 'All alternatives failed', no_working: 'All selected sources failed',
}
const linkClass = 'inline-flex min-h-10 max-w-full items-center gap-1 font-medium text-primary underline underline-offset-4 focus-visible:outline-ring max-md:min-h-11'

export async function fetchRecommendations(signal) {
  const { data } = await api.get('/analytics/recommendations', { signal })
  if (!Array.isArray(data?.items) || data.items.length !== Object.keys(topics).length ||
      !Object.keys(topics).every(kind => data.items.some(row => row?.kind === kind &&
        Object.hasOwn(outcomes, row.status) && Array.isArray(row.examples)))) {
    throw new Error('Invalid recommendations')
  }
  return data
}

function Examples({ item }) {
  if (item.kind === 'capacity' || !item.examples.length) return null
  return <details className="rounded-md border px-3" open={item.examples.length <= 3}>
    <summary className="cursor-pointer py-2 font-medium focus-visible:outline-ring max-md:min-h-11">Affected {
      { failed: 'accounts', blank: 'accounts', schedules: 'periods', backup: 'channels', duration: 'checks' }[item.kind]
    } ({item.matches})</summary>
    {item.examples.length < item.matches && <p>Showing the first {item.examples.length} results.</p>}
    <ul className="max-h-60 divide-y overflow-auto">
      {item.examples.map(row => {
        if (row.provider_id) return <li key={row.provider_id}>
          <Link className={linkClass} to={'/stats?tab=providers&days=7&provider_id=' + row.provider_id + '&issue=' + item.kind}>
            Account #{row.provider_id}
          </Link>
          <p className="pb-2">{row.hits} of {row.samples} affected ({(100 * row.hits / row.samples).toFixed(1)}%)
            {' · ' + row.affected_runs + ' checks with findings'}</p>
        </li>
        if (row.channel_id) return <li key={row.channel_id}>
          <ChannelDetailsLink channelId={row.channel_id} runId={item.run_id} className={linkClass}>
            Channel #{row.channel_id}
          </ChannelDetailsLink>
          {backupReasons[row.reason] && <span> · {backupReasons[row.reason]}</span>}
        </li>
        if (row.run_id) return <li key={row.run_id}>
          <Link className={linkClass} to={runLocation(row.run_id)}>Run #{row.run_id}</Link>
          {' · ' + Math.round(row.seconds / 60) + ' min'}
        </li>
        return <li className="py-2" key={row.period_id}>Period #{row.period_id} · {row.events} recorded events</li>
      })}
    </ul>
  </details>
}

function Recommendation({ item, compact }) {
  const limit = item.examples[0]?.limit
  const topic = item.kind === 'capacity' && Object.hasOwn(capacityTopics, limit)
    ? capacityTopics[limit] : topics[item.kind]
  const state = outcomes[item.status]
  const status = <span className={'rounded-md border px-2 py-1 text-xs font-medium ' + state.style}>{state.label}</span>
  const actions = <>
    <Link className={linkClass} to={topic.to}>
      {topic.label}<ArrowUpRight aria-hidden="true" className="size-4 shrink-0" />
    </Link>
    {item.run_id && <Link className={linkClass} to={runLocation(item.run_id)}>Run #{item.run_id}</Link>}
  </>
  const details = <>
    <p className="text-muted-foreground"><strong>Threshold</strong> · {item.threshold}</p>
    {item.status === 'review' && <p className="rounded-md bg-muted p-3">{topic.review}</p>}
    {item.status === 'insufficient' && <p className="text-muted-foreground">{topic.missing}</p>}
    <Examples item={item} />
  </>
  if (compact) return <ResultCard title={topics[item.kind].title} status={status} reason={item.sample}
    actions={actions} summary="Review criteria">{details}</ResultCard>
  return <article className="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-4 text-sm wrap-anywhere">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-base font-semibold">{topics[item.kind].title}</h3>
      {status}
    </header>
    <p>{item.sample}</p>
    {details}
    <footer className="mt-auto flex flex-wrap items-center justify-between gap-x-3 border-t pt-1">
      {actions}
    </footer>
  </article>
}

export function RecommendationList({ data }) {
  const compact = useCompactView()
  const reviews = data.items.filter(item => item.status === 'review')
  const remaining = data.items.filter(item => item.status !== 'review')
  const missing = remaining.filter(item => item.status === 'insufficient').length
  return <>
    <div className="space-y-1 text-sm text-muted-foreground">
      <p className="font-medium text-foreground" role="status">{reviews.length} of {data.items.length} topics to review
        {missing > 0 && ' · Insufficient data for ' + missing}
        {' · ' + data.from_day + ' – ' + data.to_day + ' UTC'}</p>
      <p>{data.checks} completed checks with measured streams and saved counters, including {data.full_checks} Full Checks.
        Scheduler history is assessed separately.</p>
      <p>These are review thresholds. Opening a setting leaves your configuration unchanged.</p>
      {data.report_unavailable && <p role="alert">The latest report is missing, unreadable or too large to inspect here.
        Wait reasons and channel selections are unavailable.</p>}
    </div>
    <div className="grid gap-4 lg:grid-cols-2">
      {[...reviews, ...remaining].map(item => <Recommendation key={item.kind} item={item} compact={compact} />)}
    </div>
  </>
}

export default function Recommendations() {
  const { data, loading, failed, retry } = useTelemetryRequest(fetchRecommendations)
  return <section aria-label="Recommendations" className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-xl font-semibold">Recommendations</h2>
      <Button className="max-md:min-h-11 max-md:max-w-full max-md:whitespace-normal" variant="outline" onClick={retry} disabled={loading}>
        <RefreshCw className="mr-2 size-4" aria-hidden="true" />{failed ? 'Try again' : 'Refresh recommendations'}
      </Button>
    </div>
    {loading ? <p role="status">Reviewing the last seven UTC days…</p>
      : failed ? <p role="alert">Could not review saved checks for the last seven UTC days.</p>
        : data && <RecommendationList data={data} />}
  </section>
}
