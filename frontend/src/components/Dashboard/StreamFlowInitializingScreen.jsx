import { useState } from 'react'
import { Button } from '@/components/ui/button.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Progress } from '@/components/ui/progress.jsx'
import { useVisiblePolling } from '@/hooks/use-visible-polling.js'
import { useToast } from '@/hooks/use-toast.js'
import { getStartupDurationDisplay } from '@/lib/startup-duration-display.js'
import { automationAPI } from '@/services/api.js'
import { Loader2, Pause } from 'lucide-react'

function StartupFullCheck({ run, busy, onPause }) {
  if (!run?.auto_resume_pending || !run.run_id) return null
  return <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-sm">
    <div role="status">
      <strong>Full Check · Auto-resume pending</strong>
      <p>StreamFlow will continue the saved check once it refreshes the Dispatcharr data.</p>
    </div>
    {run.can_pause && <Button variant="outline" disabled={busy || run.pause_requested} onClick={onPause}>
      <Pause className="mr-2 size-4" />Keep paused
    </Button>}
  </div>
}

// The startup gate hides the dashboard and its shared poller until the first
// inventory is ready. Read only automation status, and stop if no recovery waits.
function StartupRecovery() {
  const [run, setRun] = useState()
  const [busy, setBusy] = useState(false)
  const { toast } = useToast()
  const refresh = useVisiblePolling(async signal => {
    try {
      const { data } = await automationAPI.getStatus({ signal, timeout: 10000 })
      if (!signal.aborted) setRun(data.run_status?.auto_resume_pending ? data.run_status : null)
    } catch {
      if (!signal.aborted) setRun(undefined)
    }
  }, 5000, run !== null)
  async function pause() {
    setBusy(true)
    try {
      await automationAPI.pauseRun(run.run_id)
      toast({ title: 'Pause requested' })
    } catch {
      toast({ title: 'Could not pause the Full Check. Review its current status.', variant: 'destructive' })
    } finally {
      refresh()
      setBusy(false)
    }
  }
  return <StartupFullCheck run={run} busy={busy} onPause={pause} />
}

export default function StreamFlowInitializingScreen({ initialization = null, run, busy, onPause }) {
  const progress = Number.isFinite(Number(initialization?.percentage))
    ? Math.max(0, Math.min(100, Number(initialization.percentage)))
    : 0
  const durationDisplay = getStartupDurationDisplay(initialization || {})

  return (
    <div className="flex min-h-[calc(100vh-8rem)] items-center justify-center">
      <Card className="w-full max-w-4xl">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-2xl">
            <Loader2 className="h-5 w-5 animate-spin text-primary" />
            Initializing StreamFlow
          </CardTitle>
          <CardDescription>Preparing Dispatcharr cache</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex items-center justify-between gap-3 text-sm">
            <span className="text-muted-foreground">
              {initialization?.message || 'Loading channels, streams, playlists and profiles'}
            </span>
            <span className="tabular-nums text-muted-foreground">{Math.round(progress)}%</span>
          </div>
          <Progress value={progress} className="h-2" />
          <div className="grid gap-2 text-sm text-muted-foreground sm:grid-cols-2">
            <div>
              <span className="font-medium text-foreground">Elapsed:</span>
              <span className="ml-2 tabular-nums">{durationDisplay.elapsedLabel || 'Starting...'}</span>
            </div>
            <div className="sm:text-right">
              <span className="font-medium text-foreground">{durationDisplay.estimateLabel}:</span>
              <span className="ml-2 tabular-nums">{durationDisplay.estimateValue}</span>
              <div className="text-xs text-muted-foreground">
                {durationDisplay.estimateHint}
              </div>
            </div>
          </div>
          {onPause ? <StartupFullCheck run={run} busy={busy} onPause={onPause} />
            : initialization?.inProgress && <StartupRecovery />}
          <p className="text-sm text-muted-foreground">
            The dashboard will load automatically when startup is complete.
          </p>
        </CardContent>
      </Card>
    </div>
  )
}
