import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, RotateCcw, Search } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { playbackStabilityAPI } from '@/services/api.js'
import { createVisiblePoller } from '@/lib/visible-poller.js'
import { useToast } from '@/hooks/use-toast.js'

function providerLabel(row) {
  if (!row.provider_id) return '—'
  return `${row.provider_name?.trim() || 'Unknown'} (${row.provider_id})`
}

function PlaybackStart({ seconds }) {
  const date = Number.isFinite(seconds) && seconds > 0 ? new Date(seconds * 1000) : null
  if (!date || !Number.isFinite(date.getTime())) return <span className="text-muted-foreground">Unavailable</span>
  return <time dateTime={date.toISOString()} className="whitespace-nowrap">
    {date.toLocaleDateString()}{' '}
    <span className="block text-xs text-muted-foreground">{date.toLocaleTimeString()}</span>
  </time>
}

const recent = { search: '', sort: 'recent', order: 'desc', page: 1 }
const columns = [
  ['stream_name', 'Stream source', 'asc'],
  ['provider', 'Provider', 'asc'],
  ['started_at', 'Last start', 'desc'],
  ['observed_seconds', 'Observed', 'desc'],
  ['stalled_seconds', 'Stalled', 'desc'],
  ['failovers', 'Failovers', 'desc'],
  ['score', 'Stability', 'asc'],
]

export function sortHistory(view, key) {
  const firstOrder = columns.find(([column]) => column === key)[2]
  const order = view.sort === key ? (view.order === 'asc' ? 'desc' : 'asc') : firstOrder
  return { ...view, sort: key, order, page: 1 }
}

function HistoryTable({ streams, view, onChange }) {
  const scroller = useRef(null)
  useEffect(() => {
    scroller.current.scrollTop = 0
  }, [view])

  return <div ref={scroller} className="max-h-[28rem] overflow-auto rounded-md border">
    <table className="w-full min-w-[50rem] text-sm tabular-nums [&_td]:px-3 [&_td]:py-2">
      <caption className="sr-only">Passive playback stability history</caption>
      <thead className="sticky top-0 z-10 bg-card"><tr className="border-b text-left">
        {columns.map(([key, label]) => {
          const active = view.sort === key
          const ascending = view.order === 'asc'
          const Icon = active ? (ascending ? ArrowUp : ArrowDown) : ArrowUpDown
          return <th key={key} scope="col" aria-sort={active ? (ascending ? 'ascending' : 'descending') : undefined}>
            <button type="button" className="flex w-full items-center gap-1 whitespace-nowrap px-3 py-3 hover:bg-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              onClick={() => onChange(sortHistory(view, key))}>
              {label}<Icon aria-hidden="true" className={active ? 'size-4 text-primary' : 'size-3.5 text-muted-foreground'} />
            </button>
          </th>
        })}
      </tr></thead>
      <tbody>{streams.map(row => <tr key={row.stream_id} className="border-b last:border-0 hover:bg-muted/50">
        <td className="max-w-72 [overflow-wrap:anywhere]"><NetworkText>{row.stream_name || `Stream ${row.stream_id}`}</NetworkText></td>
        <td className="max-w-48 [overflow-wrap:anywhere]"><NetworkText>{providerLabel(row)}</NetworkText></td>
        <td><PlaybackStart seconds={row.started_at} /></td>
        <td>{Math.floor(row.observed_seconds / 60)} min</td><td>{Math.round(row.stalled_seconds)} s</td><td>{row.failovers}</td>
        <td>{row.eligible && typeof row.score === 'number' ? `${Math.round(row.score * 100)}%` : 'Not enough data'}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

export function PlaybackStabilityHistory({ status, view = recent, onChange, pending = false }) {
  if (!status) return <p className="text-sm text-muted-foreground">Loading playback history…</p>
  if (!status.enabled) return <p className="text-sm text-muted-foreground">Recording is off. Playback history has no effect on quality scoring.</p>
  const { streams = [], page = 1, page_size: size = 50, matched_streams: matches = streams.length, total_streams: total = matches } = status
  const pages = Math.ceil(matches / size)
  const start = (page - 1) * size
  const changed = Boolean(view.search || view.sort !== 'recent' || view.page !== 1)
  return <div className="space-y-3">
    <p className="text-sm text-muted-foreground">
      {status.recording ? `${status.active_playbacks} playback sessions observed` : 'Waiting for playback data'}.
      A score requires at least 10 observed minutes and 60 valid samples per source.
    </p>
    {status.error && <p role="alert" className="text-sm text-destructive"><NetworkText>{status.error}</NetworkText></p>}
    {!total && !changed ? <p className="text-sm text-muted-foreground">No playback history yet. Streams without sufficient history keep their existing quality score.</p> :
      <div className="min-w-0 space-y-2" aria-busy={pending}>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-[1_1_15rem]">
            <Search aria-hidden="true" className="absolute left-3 top-3 size-4 text-muted-foreground" />
            <Input type="search" autoComplete="off" maxLength={160} className="pl-9"
              aria-label="Search by stream source, provider name or ID" placeholder="Search source, provider or ID"
              value={view.search} onChange={event => onChange({ ...view, search: event.target.value, page: 1 })} />
          </div>
          <Button type="button" variant="outline" size="sm" disabled={!changed} onClick={() => onChange(recent)}>
            <RotateCcw aria-hidden="true" />Reset view
          </Button>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <span role="status">{pending ? 'Updating history…' :
            matches ? <>{start + 1}–{start + streams.length} of {matches} {matches === 1 ? 'source' : 'sources'}
              {matches !== total && ` · ${total} total`}{view.sort === 'recent' && ' · Most recent first'}</> :
              'No matching sources. Try another name or ID.'}</span>
          {pages > 1 && <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="icon" className="size-8" aria-label="Previous page"
              disabled={pending || page <= 1} onClick={() => onChange({ ...view, page: page - 1 })}><ChevronLeft /></Button>
            <span className="tabular-nums">Page {page} of {pages}</span>
            <Button type="button" variant="outline" size="icon" className="size-8" aria-label="Next page"
              disabled={pending || page >= pages} onClick={() => onChange({ ...view, page: page + 1 })}><ChevronRight /></Button>
          </div>}
        </div>
        {streams.length > 0 && <>
          <HistoryTable streams={streams} view={view} onChange={onChange} />
          <p className="text-xs text-muted-foreground">
            Last start shows when the most recently observed Dispatcharr session for each source began, in your local time.
            A session can start before a source switch. Older records may lack a start time.
          </p>
        </>}
      </div>}
  </div>
}

export function PlaybackStabilityScoring({ weights, onChange, recordingEnabled, loadError = false }) {
  return <div className="space-y-3 rounded-md border p-3">
    <div className="flex items-center gap-3">
      <Switch id="use_playback_stability" checked={weights.use_playback_stability === true}
        disabled={loadError || !recordingEnabled}
        onCheckedChange={checked => onChange('use_playback_stability', checked)} />
      <Label htmlFor="use_playback_stability">Use Playback Stability</Label>
    </div>
    <p className="text-xs text-muted-foreground">
      {loadError ? 'Recording settings could not load. Reload before changing this option.' : !recordingEnabled ? 'Enable Record Playback Stability in Settings → Monitoring first.' :
        'Apply a bounded deduction for observed stalls and failovers. Streams without sufficient history keep their existing quality score.'}
    </p>
    <Label htmlFor="playback_stability_weight">Playback Stability Weight</Label>
    <Input id="playback_stability_weight" type="number" min="0" max="1" step="0.05"
      disabled={loadError || !recordingEnabled || weights.use_playback_stability !== true}
      value={weights.playback_stability_weight ?? 0.15}
      onChange={e => onChange('playback_stability_weight', Math.max(0, Math.min(1, Number(e.target.value) || 0)))} />
    <p className="text-xs text-muted-foreground">0.15 limits the deduction to 15% of the quality score. Stable and unobserved sources receive no deduction.</p>
  </div>
}

function PlaybackHistoryPanel({ revision }) {
  const [view, setView] = useState(recent)
  const [status, setStatus] = useState(null)
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    // Cancel the previous query, including any in-flight background refresh.
    const poller = createVisiblePoller({
      intervalMs: 15000,
      poll: async signal => {
        try {
          const { data } = await playbackStabilityAPI.getHistory(view, { signal })
          if (signal.aborted) return
          setStatus(data)
          setFailed(false)
          // Retention or a replaced source can shrink the last page.
          if (data.page !== view.page) setView({ ...view, page: data.page })
        } catch {
          if (!signal.aborted) {
            setFailed(true)
            // Do not present an older page as a match for the new query.
            setStatus(null)
          }
        } finally {
          if (!signal.aborted) setPending(false)
        }
      },
    })
    const timer = setTimeout(() => poller.start(), view.search ? 250 : 0)
    return () => {
      clearTimeout(timer)
      poller.stop()
    }
  }, [view, revision])

  return <>
    {failed && <p role="alert" className="text-sm text-destructive">Playback history could not load. Retrying automatically.</p>}
    {!failed && <PlaybackStabilityHistory status={status} view={view} pending={pending}
      onChange={next => {
        setPending(true)
        setView(next)
      }} />}
  </>
}

export default function PlaybackStabilitySettings() {
  const [config, setConfig] = useState(null)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const { toast } = useToast()
  useEffect(() => {
    const controller = new AbortController()
    playbackStabilityAPI.getConfig({ signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setConfig(data)
    }).catch(() => {
      if (!controller.signal.aborted) setError('Playback Stability settings could not load. Reload before saving.')
    })
    return () => controller.abort()
  }, [])
  const save = async () => {
    setSaving(true)
    try {
      const { data } = await playbackStabilityAPI.updateConfig(config)
      setConfig(data)
      toast({ title: 'Playback Stability settings saved' })
      setRevision(value => value + 1)
    } catch {
      toast({ title: 'Playback Stability settings could not save', variant: 'destructive' })
    } finally { setSaving(false) }
  }
  return <Card>
    <CardHeader><CardTitle>Playback Stability</CardTitle><CardDescription>Observe actual Dispatcharr playback without opening additional provider connections. Recording and profile scoring are off by default.</CardDescription></CardHeader>
    <CardContent className="space-y-4">
      {error && <p role="alert" className="text-destructive"><NetworkText>{error}</NetworkText></p>}
      {!config && !error && <p>Loading playback settings…</p>}
      {config && <>
        <div className="flex items-center gap-3"><Switch id="record_playback_stability" checked={config.enabled} onCheckedChange={enabled => setConfig({ ...config, enabled })} />
          <Label htmlFor="record_playback_stability">Record Playback Stability</Label></div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2"><Label htmlFor="playback_poll_interval">Poll interval (seconds)</Label><Input id="playback_poll_interval" type="number" min="5" max="60" value={config.poll_interval_seconds} onChange={e => setConfig({ ...config, poll_interval_seconds: Number(e.target.value) })} /></div>
          <div className="space-y-2"><Label htmlFor="playback_retention">History retention (days)</Label><Input id="playback_retention" type="number" min="1" max="30" value={config.retention_days} onChange={e => setConfig({ ...config, retention_days: Number(e.target.value) })} /></div>
        </div>
        <p className="text-sm text-muted-foreground">Scoring is enabled separately for each profile in Stream Checking → Stream Quality Scoring. Normal session endings and API outages are not counted as failures.</p>
        <PlaybackHistoryPanel revision={revision} />
        <div className="flex justify-end"><Button onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save Playback Stability'}</Button></div>
      </>}
    </CardContent>
  </Card>
}
