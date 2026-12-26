import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { Button } from '@/components/ui/button.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { ChannelScoreExplanation } from '@/components/Automation/ScorePreview.jsx'
import { channelsAPI } from '@/services/api.js'

const sections = ['Overview', 'Streams', 'Quality history', 'Matching', 'Logs']
const labels = { working: 'Working', failed: 'Failed', quality: 'Quality issues', blank: 'Black screen',
  freeze: 'Frozen picture', silence: 'Silence', unchecked: 'Unverified' }
const time = value => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : 'Time unavailable'
const issueNames = list => list.map(code => labels[code] || code).join(' · ')
const dateLabel = report => '#' + report.run_id + ' · ' + time(report.timestamp)
const link = 'inline-flex min-h-10 items-center text-sm underline underline-offset-4'

function ReportLink({ report, channelId }) {
  const { search } = useLocation()
  const params = new URLSearchParams(search)
  const target = new URLSearchParams({ run_id: report.run_id, channel_id: channelId })
  if (Number(params.get('result_run')) === report.run_id && params.get('result_filter')) {
    target.set('category', params.get('result_filter'))
  } else if (Number(params.get('run_id')) === report.run_id) {
    for (const name of ['provider_id', 'profile_id', 'category', 'change', 'baseline_id']) {
      if (params.get(name)) target.set(name, params.get(name))
    }
  }
  return <Link className={link} to={'/changelog?' + target}>
    View run #{report.run_id} in Changelog
  </Link>
}

function Summary({ report }) {
  const values = report.results
  if (!values.length) return <p>No stream results in this report.</p>
  return <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
    {['working', 'failed', 'quality', 'unchecked'].map(tag => <div key={tag} className="rounded-lg border p-3">
      <dt className="text-xs text-muted-foreground">{labels[tag]}</dt>
      <dd className="text-xl font-semibold tabular-nums">{values.filter(row => row.outcomes.includes(tag)).length}</dd>
    </div>)}
  </dl>
}

export function Sample({ row }) {
  const values = [row.resolution, row.fps != null && String(row.fps).replace(/\s*fps$/i, '') + ' fps',
    row.bitrate, row.video_codec, row.audio_codec].filter(Boolean)
  return <li className="space-y-1 py-3">
    <div className="flex flex-wrap justify-between gap-2">
      <strong><NetworkText>{row.stream || 'Stream'}</NetworkText> #{row.stream_id ?? 'unknown'}</strong>
      <span className="font-medium">{issueNames(row.outcomes)}</span>
    </div>
    <div className="text-muted-foreground">
      {row.rank != null && <span>{row.rank_source === 'selection' ? 'Rank' : 'Report position'} {row.rank} · </span>}
      {row.provider_id != null ? <span>Account #{row.provider_id} <NetworkText>{row.provider}</NetworkText></span> : 'Account unknown'}
      {row.profile && <> · <NetworkText>{row.profile}</NetworkText></>}
      {row.timestamp && <> · {time(row.timestamp)}</>}
    </div>
    {row.measured && values.length > 0 && <p><NetworkText>{values.join(' · ')}</NetworkText></p>}
    {row.reason && <p><NetworkText>{row.reason}</NetworkText></p>}
    {!!row.unverified?.length && <p className="text-xs text-muted-foreground">Not verified · {issueNames(row.unverified)}</p>}
  </li>
}

function Current({ current }) {
  if (!current) return <p role="status">No current inventory for this channel. Saved results are shown separately.</p>
  return <div className="space-y-1 rounded-lg bg-muted/50 p-3">
    <h4 className="font-semibold">Current assignment</h4>
    <p>{current.streams.length} assigned streams{current.group_id && ' · Group #' + current.group_id}</p>
    <p>Profile · <NetworkText>{current.profile || 'No active period profile'}</NetworkText>
      {current.profile_id && ' (#' + current.profile_id + ')'}
      {current.period && <> · <NetworkText>{current.period}</NetworkText></>}
      {current.source && ' · ' + current.source}
    </p>
    {current.epg && <p>EPG override · <NetworkText>{current.epg}</NetworkText></p>}
  </div>
}

function Matching({ matching }) {
  if (!matching) return <p>No channel-specific rules saved.</p>
  return <div>
    <h4 className="font-semibold">Current channel rules</h4>
    <p>{matching.enabled ? 'Enabled' : 'Disabled'} · TVG-ID {matching.tvg ? 'on' : 'off'}</p>
    <ul className="divide-y">
      {matching.rules.map((rule, index) => <li className="space-y-1 py-3" key={index}>
        <p>Priority {rule.priority} · {rule.providers?.length ? 'Accounts #' + rule.providers.join(', #') : 'All accounts'}</p>
        <code className="block rounded bg-muted p-2 whitespace-pre-wrap [overflow-wrap:anywhere]">
          <NetworkText>{rule.pattern || 'Pattern hidden'}</NetworkText>
        </code>
      </li>)}
    </ul>
  </div>
}

function RunEvents({ report }) {
  return <div className="space-y-2 rounded-lg border p-3">
    <h4 className="font-semibold">{dateLabel(report)}</h4>
    {report.events.map((event, i) => <div key={i}>
      <strong>{event.step}</strong>{event.status && ' · ' + event.status}
      {event.error && <span className="text-destructive"> · Error recorded</span>}
      <p className="text-muted-foreground">
        {Object.entries(event.counts).map(([k, v]) => v + ' ' + k.replace(/_count$/, '').replaceAll('_', ' ')).join(' · ')}
      </p>
      {!!event.stream_ids?.length && <p>Streams #{event.stream_ids.join(', #')}</p>}
    </div>)}
    {report.results.filter(r => r.problem || r.reason).map((r, i) => <p key={i}>
      Stream #{r.stream_id} · <NetworkText>{r.reason || issueNames(r.outcomes)}</NetworkText>
    </p>)}
  </div>
}

export function ChannelView({ data }) {
  const [selected, setSelected] = useState(data.selected)
  const { current, matching, history, channel_id: id } = data
  const report = history.find(row => row.run_id === selected)
  return <div className="min-w-0 space-y-3 text-sm wrap-anywhere">
    <h3 className="text-xl font-semibold"><NetworkText>{current?.name || report?.channel || 'Channel'}</NetworkText></h3>
    {current?.name && report?.channel && current.name !== report.channel &&
      <p role="status">Saved under a different name · <NetworkText>{report.channel}</NetworkText></p>}
    {!!data.unreadable?.length && <p role="alert">Incomplete reports · #{data.unreadable.join(', #')}</p>}
    {report ? <label className="block space-y-1 font-medium">
      <span>Saved report</span>
      <select value={selected} className="block h-11 w-full rounded-md border bg-background px-2"
        onChange={event => setSelected(Number(event.target.value))}>
        {history.map(r => <option key={r.run_id} value={r.run_id}>{dateLabel(r)}</option>)}
      </select>
    </label> : <p>No saved checks for this channel.</p>}
    <Tabs defaultValue="Overview">
      <TabsList className="grid h-auto w-full grid-cols-2 gap-1 sm:grid-cols-5" aria-label="Channel details">
        {sections.map(label => <TabsTrigger key={label} value={label} className="min-h-10">{label}</TabsTrigger>)}
      </TabsList>
      <TabsContent value="Overview" className="space-y-3">
        <Current current={current} />
        {report && <>
          <Summary report={report} />
          <RunEvents report={report} />
          <ReportLink channelId={id} report={report} />
        </>}
      </TabsContent>
      <TabsContent value="Streams" className="space-y-3">
        {current && <details className="rounded-lg border p-3" open={!report}>
          <summary className="cursor-pointer font-semibold">Current order · {current.streams.length} streams</summary>
          <ol className="mt-2 space-y-2">
            {current.streams.map(s => <li key={s.position}>
              {s.position}. <NetworkText>{s.name || 'Stream'}</NetworkText> #{s.id ?? 'unknown'}
              {s.provider_id && ' · Account #' + s.provider_id}
            </li>)}
          </ol>
        </details>}
        {report && <>
          <h4 className="font-semibold">Results from run #{report.run_id}</h4>
          <ul className="divide-y">{report.results.map((r, i) => <Sample key={i} row={r} />)}</ul>
          {!!report.results.length && <ChannelScoreExplanation key={selected} channelId={id} runId={selected} />}
        </>}
      </TabsContent>
      <TabsContent value="Quality history" className="space-y-3">
        {data.more && <p>Showing seven recent checks plus any older selected run.</p>}
        {history.map(row => <div key={row.run_id} className="space-y-2 rounded-lg border p-3">
          <h4 className="font-medium">{dateLabel(row)}</h4>
          <Summary report={row} />
          <details>
            <summary className="cursor-pointer py-2">Stream measurements</summary>
            <ul className="divide-y">{row.results.map((r, i) => <Sample key={i} row={r} />)}</ul>
          </details>
          <ReportLink report={row} channelId={id} />
        </div>)}
      </TabsContent>
      <TabsContent value="Matching"><Matching matching={matching} /></TabsContent>
      <TabsContent value="Logs" className="space-y-3">
        <p className="text-muted-foreground">Recorded channel events, changes and errors from the listed reports</p>
        {history.map(row => <RunEvents report={row} key={row.run_id} />)}
      </TabsContent>
    </Tabs>
  </div>
}

export default function ChannelDetails({ channelId, runId }) {
  const [state, setState] = useState(null)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState(null)
    channelsAPI.getDetails(channelId, runId ? { run_id: runId } : {}, controller.signal)
      .then(({ data }) => {
        if (controller.signal.aborted) return
        if (data.channel_id !== Number(channelId) || (runId && data.selected !== Number(runId))) throw new Error()
        setState({ data })
      }).catch(e => {
        if (!controller.signal.aborted) setState({ unavailable: e.response?.status === 404 })
      })
    return () => controller.abort()
  }, [channelId, runId, retry])
  if (!state) return <p role="status">Loading channel…</p>
  if (!state.data) return <p role="alert">
    {state.unavailable ? 'This channel or report is no longer available.' : 'Could not load channel details.'}
    {' '}<Button variant="outline" onClick={() => setRetry(n => n + 1)}>Retry</Button>
  </p>
  return <ChannelView data={state.data} />
}
