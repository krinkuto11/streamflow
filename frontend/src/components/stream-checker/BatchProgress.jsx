import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Progress } from '@/components/ui/progress.jsx'
import { getQueueEtaDisplay } from '@/lib/queue-eta-display.js'

export function SinceResume({ batch }) {
  if (!batch) return null
  return <p className="mt-2 text-sm text-muted-foreground tabular-nums">
    <strong className="font-medium text-foreground">Since resume</strong> · {batch.done}/{batch.total} channels processed
    {' · '}{batch.before} processed before resuming
  </p>
}

export function BatchProgress({ queue, resumedBatch }) {
  const privateText = useNetworkText()
  const done = resumedBatch?.fullDone ?? ((queue.completed || 0) + (queue.failed || 0))
  const total = resumedBatch?.fullTotal ?? (done + (queue.in_progress || 0) + (queue.queued ?? queue.queue_size ?? 0))
  if (!(total > 0)) return null
  const percent = (done / total) * 100
  const eta = getQueueEtaDisplay(queue)
  return <Card>
    <CardHeader className="pb-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle>Batch Progress</CardTitle>
        {eta.label && <span
          className={`text-sm text-muted-foreground font-medium bg-secondary/50 px-2 py-1 rounded-md ${eta.pulse ? 'animate-pulse text-primary/70' : ''}`}
          title={privateText(eta.title)}>
          {eta.label}
        </span>}
      </div>
      <CardDescription>{resumedBatch ? 'Full Check · ' : 'Checking '}{total} channels</CardDescription>
    </CardHeader>
    <CardContent className="space-y-2">
      <div className="flex justify-between gap-2 text-sm">
        <span className="text-muted-foreground">{done} of {total} channels processed</span>
        <span className="font-medium">{Math.round(percent)}%</span>
      </div>
      <Progress aria-label={resumedBatch ? 'Full Check progress' : 'Batch progress'}
        aria-valuenow={Math.round(percent)} value={percent} className="h-2" />
      <SinceResume batch={resumedBatch} />
    </CardContent>
  </Card>
}
