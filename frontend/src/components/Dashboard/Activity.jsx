import { Activity, Cpu, Database, Eye, Pause, Play, Trash2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Button } from '@/components/ui/button.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { ChannelOverlap } from '@/components/stream-checker/ChannelOverlap.jsx'

export function SystemSummary({ health, viewers }) {
  const checks = health?.checks || []
  const flagged = checks.filter(row => ['warning', 'error'].includes(row.status)).length
  const access = checks.find(row => row.id === 'access')
  const hardware = checks.find(row => row.id === 'hardware')
  const ready = checks.some(row => row.id === 'udi' && row.status === 'ok')
  const rows = [
    [Activity, 'System Health', !checks.length ? 'Unavailable' : flagged ? flagged + ' to review'
      : checks.some(row => row.status === 'unknown') ? 'Some checks unverified' : 'Checks passed', '/settings#system-health'],
    [Database, 'Dispatcharr', access?.status === 'error' ? 'Access paused' : access?.status === 'warning' ? 'Retry pending'
      : ready ? 'Cache ready · API unverified' : 'Cache unverified', '/settings#connection'],
    [Cpu, 'CPU / GPU', hardware?.detail || 'Decoder unknown', '/stream-checker#hardware_acceleration_enabled'],
    [Eye, 'Viewers', viewers?.total_real_clients != null ? viewers.total_real_clients + ' clients' : 'Unavailable', '/stream-monitoring'],
  ]
  return <section aria-label="System overview" className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
    {rows.map(([Icon, name, value, to]) => <Link key={name} to={to}
      className="flex items-center gap-2 rounded-lg border bg-card p-3 text-sm transition-colors hover:border-primary focus-visible:ring-2 focus-visible:ring-primary">
      <Icon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
      <span className="flex flex-1 items-baseline justify-between gap-2 sm:flex-col sm:gap-1">
        <span className="font-medium">{name}</span>
        <span className="text-right text-xs text-muted-foreground sm:text-left">{value}</span>
      </span>
    </Link>)}
  </section>
}

export function MaintenanceButtons({ run, busy, onCommand }) {
  if (!run?.run_id) return null
  return <>
    {run.can_pause && <Button variant="outline" disabled={busy || run.pause_requested}
      onClick={() => onCommand('pause')}><Pause className="mr-2 size-4" />{run.auto_resume_pending ? 'Keep paused' : 'Pause'}</Button>}
    {run.can_resume && <Button disabled={busy}
      onClick={() => onCommand('resume')}><Play className="mr-2 size-4" />{run.auto_resume_pending ? 'Resume now' : 'Resume'}</Button>}
    {run.can_discard && <Button variant="outline" disabled={busy}
      onClick={() => onCommand('discard')}><Trash2 className="mr-2 size-4" />Discard paused run</Button>}
  </>
}

export function LiveCheckFacts({ view, run }) {
  const { wait, timing } = view
  return <div className="space-y-2 text-sm">
    <div className="flex flex-wrap gap-x-4 gap-y-1">
      {!view.measuring && !view.selecting && <span>{view.channels}</span>}<span>{view.streams}</span>
      <span>{timing.remaining}</span>
      {timing.end && <span>Estimated finish {timing.end}{timing.confidence && ' (' + timing.confidence + ' confidence)'}</span>}
    </div>
    {view.measuring && !view.steadyOverlap && !view.overlapChannels?.length && <div className="text-xs text-muted-foreground">
      {wait || 'No wait reason reported'}
    </div>}
    <ChannelOverlap view={view} />
    {run.pause_requested && <p role="status">Waiting for the checker to reach a safe stopping point.</p>}
    {run.resume_blocked_reason && <p role="alert" className="text-destructive">
      <NetworkText>{run.resume_blocked_reason}</NetworkText> Discard the paused run to start a new Full Check from Run automation.
    </p>}
  </div>
}
