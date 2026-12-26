import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, CheckCircle2, CircleAlert, CircleHelp, Download, FileSearch, Loader2, MinusCircle, RefreshCw, XCircle } from 'lucide-react'
import { api } from '@/services/api'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'

const labels = {
  ok: ['Passed', CheckCircle2, 'text-emerald-700 dark:text-emerald-400'],
  error: ['Error', XCircle, 'text-destructive'],
  warning: ['Review', CircleAlert, 'text-amber-700 dark:text-amber-400'],
  unknown: ['Unverified', CircleHelp, 'text-muted-foreground'],
  skipped: ['Skipped', MinusCircle, 'text-muted-foreground'],
}

const sections = [
  ['Connections and services', ['dispatcharr_config', 'access', 'compatibility', 'udi', 'services', 'teamarr', 'shadow', 'policies']],
  ['Database and storage', ['database', 'schema', 'integrity', 'data', 'temp']],
  ['Media and hardware', ['hardware', 'idle']],
]

export function HealthCheck({ row }) {
  const [label, Icon, color] = labels[row.status] || labels.unknown
  return <li className="grid gap-1 py-3 sm:grid-cols-[minmax(12rem,1fr)_2fr] sm:gap-4">
    <div>
      <h4 className="font-medium">{row.title}</h4>
      <span className={'inline-flex items-center gap-1 text-xs ' + color}>
        <Icon className="size-3.5" aria-hidden="true" />{label}
      </span>
    </div>
    <div className="min-w-0 text-sm">
      <p>{row.detail}</p>
      {row.action && <p className="mt-1 text-muted-foreground">{row.action}</p>}
      {row.target && <Link className="mt-1 inline-block font-medium text-primary underline underline-offset-4"
        to={row.target} aria-label={'Review ' + row.title}>Review settings</Link>}
    </div>
  </li>
}

// Restrict downloads to exactly the previewed projection. The backend builds
// row content from controlled text and never returns raw external messages.
export function supportPreview(report) {
  return JSON.stringify({
    version: report.version,
    checked_at: report.checked_at,
    extended: report.extended,
    checks: report.checks.map(({ id, status, detail }) => ({ id, status, detail })),
    events: report.events.map(({ at, area, level }) => ({ at, area, level })),
  }, null, 2)
}

function saveReport(preview) {
  const url = URL.createObjectURL(new Blob([preview], { type: 'application/json' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = 'streamflow-support-' + new Date().toISOString().slice(0, 10) + '.json'
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function HealthResults({ report }) {
  const flagged = report.checks.filter(row => ['warning', 'error'].includes(row.status))
  const unverified = report.checks.filter(row => ['unknown', 'skipped'].includes(row.status))
  const groups = sections.map(([title, ids]) => [title, report.checks.filter(row =>
    ids.includes(row.id) || (ids.includes('hardware') && row.id.startsWith('media_')))])
  const grouped = new Set(groups.flatMap(([, rows]) => rows))
  groups.push(['Other checks', report.checks.filter(row => !grouped.has(row))])
  return <>
    <div role="status" className="flex flex-wrap justify-between gap-2 text-sm">
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        <strong>{flagged.length} to review</strong>
        <span>{report.checks.length - flagged.length - unverified.length} passed</span>
        <span className="text-muted-foreground">{unverified.length} unverified or skipped</span>
      </div>
      <div className="text-muted-foreground">
        {report.version && 'StreamFlow ' + report.version + ' · '}
        {report.extended ? 'Extended' : 'Local'} · <time dateTime={report.checked_at}>{new Date(report.checked_at).toLocaleString()}</time>
      </div>
    </div>
    {groups.map(([title, rows]) => rows.length > 0 && <Card key={title}>
      <CardHeader className="pb-0"><CardTitle className="text-lg">{title}</CardTitle></CardHeader>
      <CardContent><ul className="divide-y">{rows.map(row => <HealthCheck row={row} key={row.id} />)}</ul></CardContent>
    </Card>)}
  </>
}

export default function SystemHealth({ localOnly = false }) {
  const [report, setReport] = useState(null)
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [preview, setPreview] = useState('')
  const request = useRef(null)

  async function inspect(extended) {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setError('')
    setPending(extended ? 'Running extended checks…' : 'Reading local status…')
    try {
      const options = { signal: controller.signal, timeout: 60000 }
      const { data } = extended
        ? await api.post('/system-health', {}, options)
        : await api.get('/system-health', options)
      if (!controller.signal.aborted) setReport(data)
    } catch (e) {
      if (!controller.signal.aborted) {
        setError(({ 409: 'Another diagnostic is running. Please retry after it finishes.',
          429: 'Please wait at least 30 seconds between extended checks.' })[e.response?.status]
          || 'Could not load diagnostic results. Check the StreamFlow connection and retry.')
      }
    } finally {
      if (request.current === controller) {
        request.current = null
        setPending('')
      }
    }
  }

  useEffect(() => {
    inspect(false)
    return () => { request.current?.abort(); request.current = null }
  }, [])

  return <section className="space-y-4" aria-label="System Health" aria-busy={!!pending}>
    <div className="space-y-3">
      <h2 className="flex items-center gap-2 text-xl font-semibold"><Activity aria-hidden="true" />System Health</h2>
      <p className="max-w-3xl text-sm text-muted-foreground">
        Refresh reads local status. Extended checks verify Dispatcharr access and test SQLite, FFmpeg and FFprobe
        with temporary clips when playback and checks are idle. They don't change channel assignments.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={!!pending || localOnly} onClick={() => inspect(true)}>Run extended checks</Button>
        <Button type="button" variant="outline" disabled={!!pending} onClick={() => inspect(false)}>
          <RefreshCw aria-hidden="true" />Refresh
        </Button>
        <Button type="button" variant="outline" disabled={!report || !!pending || !!error}
          onClick={() => setPreview(supportPreview(report))}><FileSearch aria-hidden="true" />Preview support report</Button>
      </div>
    </div>
    {localOnly && <p className="text-sm text-muted-foreground">Only local status is available during startup.</p>}
    {pending && <p role="status" className="flex items-center gap-2"><Loader2 className="size-4 animate-spin" />{pending}</p>}
    {error && <p role="alert" className="text-sm text-destructive">{error}{report && ' Showing previous results.'}</p>}
    {report && <HealthResults report={report} />}
    <Dialog open={!!preview} onOpenChange={open => { if (!open) setPreview('') }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Preview support report</DialogTitle>
          <DialogDescription>Review the exact JSON before downloading. Recent warnings and errors include only
            the time, component and severity. No raw log messages are included. Nothing is sent automatically.</DialogDescription>
        </DialogHeader>
        <pre className="max-h-[45vh] overflow-auto rounded-md bg-muted p-3 text-xs whitespace-pre-wrap break-all">{preview}</pre>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => setPreview('')}>Cancel</Button>
          <Button type="button" onClick={() => saveReport(preview)}><Download aria-hidden="true" />Download JSON</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </section>
}
