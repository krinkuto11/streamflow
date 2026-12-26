import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer } from 'recharts'
import { ChannelDetailsLink } from '@/components/channel-details/ChannelDetailsLink.jsx'
import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Button } from '@/components/ui/button.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { matchingChannels, runLocation } from '@/lib/analytics.js'

const period = days => days === '1' ? '24 hours' : days + ' days'

function ErrorMessage({ retry, children }) {
  return <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
    {children}<Button variant="outline" onClick={retry}>Try again</Button>
  </div>
}

export function channelPoints(history) {
  const points = []
  let previous
  for (const row of history) {
    const time = Date.parse(row.timestamp)
    if (time - previous > 86400000 * 2) points.push({ timeLabel: 'No observations' })
    previous = time
    const verified = row.classified && row.available_streams + row.dead_streams > 0
    points.push({ ...row, verified, working: verified ? row.available_streams : null,
      failed: verified ? row.dead_streams : null,
      historic: row.classified ? null : row.available_streams,
      historicDead: row.classified ? null : row.dead_streams })
  }
  return points
}

function ChannelSeries({ rows, selected, days }) {
  const compact = useCompactView()
  const mask = useNetworkText()
  const navigate = useNavigate()
  const points = channelPoints(rows)
  const [limit, setLimit] = useState(20)
  const verified = points.filter(p => p.verified).length
  const gap = points.length > rows.length
  const legacy = rows.some(row => !row.classified)
  const href = row => runLocation(row.run_id, { channel_id: selected })
  const open = event => {
    const row = points[event?.activeTooltipIndex]
    if (row?.run_id) navigate(href(row))
  }
  return <>
    <div className="space-y-1 text-sm text-muted-foreground">
      <p>{verified} of {rows.length} reports with verified working or failed counts over the last {period(days)}.</p>
      <p>{rows[0].timeLabel} – {rows.at(-1).timeLabel}</p>
      {(verified !== rows.length || gap) && <p role="status">Incomplete series. Earlier, skipped and quality-only reports
        can lack these counts. Gaps over two days are marked. Open a run for all outcomes.</p>}
      {legacy && <p>Historical counts can include cached or failed streams. They cannot establish availability.</p>}
    </div>
    {(verified > 0 || legacy) && <div>
      <p className="text-sm">Select a point to open this channel in the saved run.</p>
      <div className="h-[280px]">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} className="cursor-pointer" onClick={open}>
            <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
            <XAxis dataKey="timeLabel" tick={{ fontSize: 11 }} />
            <YAxis allowDecimals={false} width={34} />
            <Tooltip contentStyle={{ borderRadius: '8px', background: 'var(--card)' }} />
            <Legend />
            <Line type="linear" dataKey="working" name="Working" stroke="#10b981" strokeWidth={2} isAnimationActive={false} />
            <Line type="linear" dataKey="failed" name="Failed" stroke="#ef4444" strokeWidth={2} strokeDasharray="5 5" isAnimationActive={false} />
            {legacy && <Line type="linear" dataKey="historic" name="Historical rows" stroke="#64748b" strokeDasharray="2 3" isAnimationActive={false} />}
            {legacy && <Line type="linear" dataKey="historicDead" name="Historical failures" stroke="#d97706" strokeDasharray="2 3" isAnimationActive={false} />}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>}
    <ul className={compact ? 'space-y-3' : 'divide-y text-sm'}>
      {points.filter(row => row.run_id).slice(-limit).reverse().map(row => {
        const counts = row.verified ? row.working + ' working · ' + row.failed + ' failed'
          : row.classified ? 'No working or failed sample' : 'Earlier or incomplete report'
        const actions = <>
          <ChannelDetailsLink channelId={selected} runId={row.run_id}>
            Channel details<span className="sr-only"> for run #{row.run_id}</span>
          </ChannelDetailsLink>
          <Link className="inline-flex min-h-10 items-center text-primary underline focus-visible:outline-ring" to={href(row)}>Run #{row.run_id}</Link>
        </>
        return <li key={row.run_id}>
          {compact ? <ResultCard title={row.timeLabel} status={row.verified ? 'Verified counts' : 'Incomplete'}
            reason={counts} actions={actions} summary="Report details">
            <p>{row.channel_name && mask(row.channel_name) + ' '}#{selected} · Run #{row.run_id}</p>
            {!row.classified ? <p>Historical counts include unverified rows and cannot establish availability.</p>
              : row.verified ? <p>{row.working + row.failed} streams with a working or failed result.</p>
                : <p>Skipped and quality-only reports can lack working or failed counts.</p>}
          </ResultCard> : <div className="flex flex-wrap items-center justify-between gap-2 py-2">
            <div>
              <p>{row.timeLabel}</p>
              <p className="text-muted-foreground">{counts}</p>
            </div>
            <div className="flex flex-wrap items-center gap-4">{actions}</div>
          </div>}
        </li>
      })}
    </ul>
    {rows.length > limit && <Button variant="outline" onClick={() => setLimit(n => n + 20)}>Show older runs</Button>}
  </>
}

export function ChannelAnalytics({ channels, history, days, selected, onSelect }) {
  const [query, setQuery] = useState('')
  const mask = useNetworkText()
  const { visible, total } = matchingChannels(channels.data ?? [], query, selected)
  return <section aria-label="Channel history" className="min-w-0 space-y-4 rounded-xl border bg-card p-4 max-md:p-3 max-md:[&_button]:min-h-11">
    <h2 className="text-xl font-semibold">Channel history</h2>
    <div className="grid items-end gap-3 sm:grid-cols-2">
      <label className="min-w-0 space-y-1 text-sm font-medium">
        <span>Find a channel</span>
        <Input type="search" className="max-md:min-h-11" placeholder="Channel name or ID" value={query} onChange={event => setQuery(event.target.value)} />
      </label>
      <label className="min-w-0 text-sm font-medium">Channel
        <select className="mt-1 h-11 w-full rounded-md border bg-background px-2 focus-visible:outline-ring md:h-10" aria-label="Channel history"
          value={selected} onChange={event => onSelect(event.target.value)} disabled={channels.loading || channels.failed}>
          <option value="">{channels.loading ? 'Loading channels…' : 'Select a channel'}</option>
          {selected && !visible.some(row => String(row.id) === selected) && <option value={selected}>Channel #{selected}</option>}
          {visible.map(row => <option key={row.id} value={row.id}>{mask(row.name)} (#{row.id})</option>)}
        </select>
      </label>
    </div>
    {channels.failed ? <ErrorMessage retry={channels.retry}>Could not load channels for the last seven days.</ErrorMessage>
      : !channels.loading && <p role="status" className="text-sm text-muted-foreground">
        {total} matching channels{total > 100 && ' · First 100 shown. Narrow your search to see more.'}
        {selected && ' · Selected channel #' + selected}
      </p>}
    {selected && (history.failed ? <ErrorMessage retry={history.retry}>
      Could not load channel #{selected} for the last {period(days)}.</ErrorMessage>
      : history.loading ? <p role="status">Loading channel #{selected}…</p>
        : !history.data?.length ? <p role="status">No reports for channel #{selected} in the last {period(days)}.</p>
          : <ChannelSeries key={selected + ':' + days} rows={history.data} selected={selected} days={days} />)}
  </section>
}
