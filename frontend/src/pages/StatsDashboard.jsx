import { useCallback, useState } from 'react'
import { useInRouterContext, useNavigate, useSearchParams } from 'react-router-dom'
import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { analyticsTab, changeFilters, runLocation } from '@/lib/analytics.js'
import ProviderAnalytics from '@/components/analytics/ProviderAnalytics.jsx'
import Recommendations from '@/components/analytics/Recommendations.jsx'
import { ChannelAnalytics } from '@/components/analytics/ChannelAnalytics.jsx'
import { CheckCards, StreamCards } from '@/components/analytics/MeasurementCards.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { Button } from '@/components/ui/button.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select.jsx'
import { LineChart, Line, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip as RechartsTooltip, Legend, ResponsiveContainer } from 'recharts'
import { api } from '@/services/api.js'
import { useTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import { TELEMETRY_DATE_RANGES } from '@/lib/telemetry-retention.js'

export async function fetchAnalyticsRows(path, signal) {
  const { data } = await api.get(path, { signal })
  if (!data?.success || !Array.isArray(data.data)) throw new Error('Invalid telemetry response')
  return data.data.map(row => {
    if (!row.timestamp) return row
    const timestamp = new Date(row.timestamp)
    return {
      ...row,
      timeLabel: timestamp.toLocaleDateString() + ' ' + timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    }
  })
}

function useAnalyticsRows(path) {
  const load = useCallback(signal => fetchAnalyticsRows(path, signal), [path])
  return useTelemetryRequest(path ? load : null)
}

function AnalyticsError({ subject, retry }) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-center gap-3 rounded-lg border p-6 text-sm">
      Could not load {subject}.
      <Button className="max-md:min-h-11" variant="outline" onClick={retry}>Try again</Button>
    </div>
  )
}

function AnalyticsPanel({ request, subject, children }) {
  if (request.failed) return <AnalyticsError subject={subject} retry={request.retry} />
  if (request.loading) return <p role="status" className="p-8 text-center">Loading {subject}…</p>
  if (!request.data.length) return <p role="status" className="p-8 text-center">No {subject} in this date range.</p>
  return children
}


export default function StatsDashboard() {
  const [params, setParams] = useState(() => new URLSearchParams())
  return useInRouterContext() ? <AnalyticsRoute /> : <Analytics params={params} setParams={setParams} />
}

function AnalyticsRoute() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  return <Analytics params={params} setParams={setParams} openRun={id => navigate(runLocation(id))} />
}

function Analytics({ params, setParams, openRun }) {
  const compact = useCompactView()
  const tab = analyticsTab(params)
  const update = patch => setParams(changeFilters(params, patch))
  const ranges = tab === 'providers'
    ? [{ value: '7', label: 'Last 7 days' }, { value: '30', label: 'Last 30 days' }]
    : TELEMETRY_DATE_RANGES
  const days = ranges.find(item => item.value === params.get('days'))?.value || '7'
  const selectedChannel = params.get('channel_id') || ''
  const overview = useAnalyticsRows(tab === 'overview' ? `/telemetry/global?days=${days}` : null)
  const channels = useAnalyticsRows(tab === 'channels' ? '/telemetry/channels/list' : null)
  const history = useAnalyticsRows(tab === 'channels' && selectedChannel
    ? `/telemetry/channels/${encodeURIComponent(selectedChannel)}?days=${days}` : null)
  // Only saved checks have stream drill-downs. Other activity remains in Changelog.
  const globalData = (overview.data ?? []).filter(row =>
    ['automation_run', 'batch_stream_check', 'single_channel_check'].includes(row.run_type))
  const pickRun = event => {
    const row = globalData[event?.activeTooltipIndex]
    if (row?.id) openRun(row.id)
  }

  return (
    <div className="min-w-0 space-y-6 motion-safe:animate-in motion-safe:fade-in motion-safe:duration-500">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
        <div>
          <h1 className="text-3xl font-bold tracking-tight text-foreground">
            System Analytics
          </h1>
          <p className="text-muted-foreground mt-1">Telemetry, health, and performance of automation jobs.</p>
        </div>

        {tab !== 'recommendations' && <div className="flex items-center gap-4">
          <Select value={days} onValueChange={value => update({ days: value })}>
            <SelectTrigger id="history-range" aria-label="Analytics date range" className="w-[180px] max-md:min-h-11">
              <SelectValue placeholder="Date Range" />
            </SelectTrigger>
            <SelectContent>
              {ranges.map((range) => (
                <SelectItem key={range.value} value={range.value}>{range.label}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>}
      </div>

      <Tabs value={tab} onValueChange={value => update({ tab: value })} className="w-full">
        <TabsList aria-label="Analytics views" className="grid h-auto w-full max-w-2xl grid-cols-2 bg-muted/50 p-1 sm:grid-cols-[1fr_1fr_1fr_1.5fr] max-md:[&_button]:min-h-11 max-md:[&_button]:whitespace-normal max-md:[&_button]:wrap-anywhere">
          <TabsTrigger value="overview" className="data-[state=active]:bg-background data-[state=active]:shadow-xs transition-all">Overview</TabsTrigger>
          <TabsTrigger value="providers" className="data-[state=active]:bg-background data-[state=active]:shadow-xs transition-all">Providers</TabsTrigger>
          <TabsTrigger value="channels" className="data-[state=active]:bg-background data-[state=active]:shadow-xs transition-all">Channels</TabsTrigger>
          <TabsTrigger value="recommendations" className="px-1 text-xs sm:text-sm">Recommendations</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="mt-6 space-y-6">
          <AnalyticsPanel request={{ ...overview, data: globalData }} subject={days === '1' ? 'checks for the last 24 hours' : 'checks for the last seven days'}>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <Card className="border-none shadow-md bg-card/50 backdrop-blur-xs">
                <CardHeader>
                  <CardTitle>Execution Duration</CardTitle>
                  <CardDescription>Select a point to open its saved run.</CardDescription>
                </CardHeader>
                <CardContent className="h-[300px]">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={globalData} className="cursor-pointer" onClick={pickRun}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="timeLabel" tick={{fontSize: 12}} />
                      <YAxis label={{ value: 'Seconds', angle: -90, position: 'insideLeft' }} />
                      <RechartsTooltip cursor={{fill: 'transparent', stroke: 'rgba(255,255,255,0.1)'}} contentStyle={{borderRadius: '8px', border: 'none', boxShadow: '0 4px 12px rgba(0,0,0,0.1)'}} />
                      <Legend />
                      <Line type="monotone" dataKey="duration_seconds" name="Duration (s)" stroke="#8884d8" strokeWidth={3} activeDot={{ r: 8 }} animationDuration={1000} />
                    </LineChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>

              <Card className="border-none shadow-md bg-card/50 backdrop-blur-xs">
                <CardHeader>
                  <CardTitle>Stream Churn Over Time</CardTitle>
                  <CardDescription>Recorded failures and streams processed by run.</CardDescription>
                </CardHeader>
                <CardContent className="h-[300px]">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={globalData} className="cursor-pointer" onClick={pickRun}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="timeLabel" tick={{fontSize: 12}} />
                      <YAxis />
                      <RechartsTooltip contentStyle={{borderRadius: '8px', border: 'none', boxShadow: '0 4px 12px rgba(0,0,0,0.1)'}} />
                      <Legend />
                      <Line type="monotone" dataKey="global_dead_count" name="Dead Streams" stroke="#ff4d4f" strokeWidth={2} dot={false} animationDuration={1000} />
                      <Line type="monotone" dataKey="total_streams" name="Streams Processed" stroke="#82ca9d" strokeWidth={2} dot={false} animationDuration={1000} />
                    </LineChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
            </div>
            <label className="flex flex-wrap items-center gap-2 text-sm">Open a saved run
              <select className="min-w-0 max-w-full rounded-md border bg-background p-2 focus-visible:outline-ring max-md:min-h-11" value=""
                onChange={event => event.target.value && openRun(event.target.value)}>
                <option value="">Select a run</option>
                {[...globalData].reverse().slice(0, 100).map(row =>
                  <option key={row.id} value={row.id}>{row.timeLabel} · #{row.id} · {row.global_dead_count} failed</option>)}
              </select>
            </label>
            {compact && <CheckCards key={days} rows={globalData} openRun={openRun} />}
          </AnalyticsPanel>
        </TabsContent>

        <TabsContent value="providers" className="mt-6 space-y-6">
          <ProviderAnalytics params={params} update={update} />
          <StreamMeasurements update={update} />
        </TabsContent>

        <TabsContent value="channels" className="mt-6">
          <ChannelAnalytics channels={channels} history={history} days={days}
            selected={selectedChannel} onSelect={id => update({ channel_id: id, run_id: null })} />
        </TabsContent>
        <TabsContent value="recommendations" className="mt-6">
          {tab === 'recommendations' && <Recommendations />}
        </TabsContent>
      </Tabs>
    </div>
  )
}

function StreamMeasurements({ update }) {
  const compact = useCompactView()
  const [open, setOpen] = useState(false)
  const [providerMetric, setProviderMetric] = useState('quality')
  const mask = useNetworkText()
  const providers = useAnalyticsRows(open ? '/telemetry/providers?days=7' : null)
  const providerData = (providers.data ?? []).map(item => ({ ...item,
    provider_name: mask(item.provider_name) + (item.provider_id ? ' (#' + item.provider_id + ')' : '') }))
  const selectProvider = id => {
    if (id) {
      update({ provider_id: id, compare_id: null, date: null, run_id: null })
      document.getElementById('history-range')?.focus()
    }
  }
  const pickProvider = event => selectProvider(providerData[event?.activeTooltipIndex]?.provider_id)
  return <details className="space-y-4 rounded-xl border p-4" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold focus-visible:outline-ring max-md:min-h-11">All accounts · Bitrate, resolution and score over seven days</summary>
    {open && <AnalyticsPanel request={providers} subject="provider stream measurements over the last seven days">
    {compact ? <StreamCards rows={providerData} select={selectProvider} /> : <>
    <Card className="border-none shadow-md bg-card/50 backdrop-blur-xs">
      <CardHeader>
        <CardTitle>Distinct streams</CardTitle>
        <CardDescription>Distinct sources and sources with a recorded failure in the last seven days.</CardDescription>
      </CardHeader>
      <CardContent className="h-[400px]">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart onClick={pickProvider} className="cursor-pointer" data={providerData} margin={{ top: 20, right: 30, left: 20, bottom: 5 }}>
            <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
            <XAxis dataKey="provider_name" />
            <YAxis />
            <RechartsTooltip contentStyle={{borderRadius: '8px', border: 'none', boxShadow: '0 4px 12px rgba(0,0,0,0.1)'}} />
            <Legend />
            <Bar dataKey="total_streams" name="Total Streams" fill="#4f46e5" radius={[4, 4, 0, 0]} animationDuration={1000} />
            <Bar dataKey="dead_streams" name="Dead Streams" fill="#ef4444" radius={[4, 4, 0, 0]} animationDuration={1000} />
          </BarChart>
        </ResponsiveContainer>
      </CardContent>
    </Card>

    <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
      <Card className="border-none shadow-md bg-card/50 backdrop-blur-xs">
        <CardHeader className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle>{providerMetric === 'quality' ? 'Average Quality Score' : 'Resolution Distribution'}</CardTitle>
            <CardDescription>
              {providerMetric === 'quality' ? 'Calculated quality index per provider' : 'Count of streams by resolution class'}
            </CardDescription>
          </div>
          <Tabs value={providerMetric} onValueChange={setProviderMetric} className="w-[180px]">
            <TabsList className="grid w-full grid-cols-2">
              <TabsTrigger value="quality">Quality</TabsTrigger>
              <TabsTrigger value="resolution">Res</TabsTrigger>
            </TabsList>
          </Tabs>
        </CardHeader>
        <CardContent className="h-[300px]">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart onClick={pickProvider} className="cursor-pointer" layout="vertical" data={providerData} margin={{ top: 5, right: 30, left: 50, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
              <XAxis type="number" domain={[0, 'auto']} />
              <YAxis dataKey="provider_name" type="category" width={100} />
              <RechartsTooltip cursor={{fill: 'rgba(255,255,255,0.05)'}} contentStyle={{borderRadius: '8px', border: 'none'}} />
              {providerMetric === 'quality' ? (
                <Bar dataKey="avg_quality_score" name="Avg Score" fill="#10b981" radius={[0, 4, 4, 0]} barSize={20} animationDuration={1000} />
              ) : (
                <>
                  <Legend />
                  <Bar dataKey="res_2160p" name="2160p (4K)" fill="#a855f7" stackId="res" />
                  <Bar dataKey="res_1080p" name="1080p" fill="#4f46e5" stackId="res" />
                  <Bar dataKey="res_720p" name="720p" fill="#22c55e" stackId="res" />
                  <Bar dataKey="res_576p" name="576p" fill="#eab308" stackId="res" />
                  <Bar dataKey="res_SD" name="SD" fill="#ef4444" stackId="res" />
                </>
              )}
            </BarChart>
          </ResponsiveContainer>
        </CardContent>
      </Card>

      <Card className="border-none shadow-md bg-card/50 backdrop-blur-xs">
        <CardHeader>
          <CardTitle>Average Bitrate</CardTitle>
          <CardDescription>Average kbps by provider</CardDescription>
        </CardHeader>
        <CardContent className="h-[300px]">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart onClick={pickProvider} className="cursor-pointer" layout="vertical" data={providerData} margin={{ top: 5, right: 30, left: 50, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
              <XAxis type="number" />
              <YAxis dataKey="provider_name" type="category" width={100} />
              <RechartsTooltip cursor={{fill: 'rgba(255,255,255,0.05)'}} contentStyle={{borderRadius: '8px', border: 'none'}} />
              <Bar dataKey="avg_bitrate_kbps" name="Avg Bitrate (kbps)" fill="#3b82f6" radius={[0, 4, 4, 0]} barSize={20} animationDuration={1000} />
            </BarChart>
          </ResponsiveContainer>
        </CardContent>
      </Card>
    </div>
    </>}
  </AnalyticsPanel>}
  </details>
}
