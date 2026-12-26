import { AlertCircle, CheckCircle2, Loader2, RefreshCw } from 'lucide-react'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Card } from '@/components/ui/card.jsx'
import { getQualityReasonDisplay } from '@/lib/quality-reason-display.js'
import { CheckerPages, ConfirmClear } from './CheckerActions.jsx'

function DeadStream({ stream, compact, busy, reviving, onRevive }) {
  const privateText = useNetworkText()
  const name = stream.stream_name || (stream.stream_id != null ? `Stream ${stream.stream_id}` : 'Unnamed stream')
  const reason = getQualityReasonDisplay({ reason_detail: stream.reason })?.text
  const title = <NetworkText>{name}</NetworkText>
  const status = <Badge variant="destructive">Dead</Badge>
  const cause = <NetworkText>{reason || 'No reason recorded'}</NetworkText>
  const date = new Date(stream.marked_dead_at)
  const details = <div className="space-y-1 text-sm text-muted-foreground wrap-anywhere">
    {stream.marked_dead_at && Number.isFinite(date.getTime()) &&
      <p>Marked dead <time dateTime={date.toISOString()}>{date.toLocaleString()}</time></p>}
    <div className="font-mono text-xs"><NetworkText>{stream.url}</NetworkText></div>
  </div>
  const action = <Button type="button" size="sm" variant="outline" aria-label={`Revive ${privateText(name)}`}
    disabled={busy || !stream.url} aria-busy={reviving} onClick={() => onRevive(stream.url)}>
    {reviving ? <Loader2 className="animate-spin" aria-hidden="true" /> : <CheckCircle2 aria-hidden="true" />}
    Revive
  </Button>
  if (compact) return <ResultCard title={title} status={status} reason={cause} actions={action}
    summary="Stream details">{details}</ResultCard>
  return <Card className="flex items-start justify-between gap-4 p-4">
    <div className="min-w-0 flex-1 space-y-1">
      <div className="flex items-center gap-2">{status}<span className="min-w-0 font-medium">{title}</span></div>
      <p className="text-sm">{cause}</p>
      {details}
    </div>
    {action}
  </Card>
}

export function DeadStreamsPanel({ streams, state, total, pagination, compact, actionLoading, onLoad, onClear, onRevive }) {
  const loading = state === 'loading'
  const busy = loading || Boolean(actionLoading)
  const RefreshIcon = loading ? Loader2 : RefreshCw
  return <div className="space-y-4">
    <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
      <div className="min-w-0 space-y-1">
        <h4 className="font-medium">Dead Streams List</h4>
        <p className="text-sm text-muted-foreground">
          Removal from channels depends on each automation profile’s Stream Checking settings.
          Revive clears the dead status without running a check.
        </p>
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" className="max-md:min-h-11"
          onClick={() => onLoad()} disabled={busy}>
          <RefreshIcon aria-hidden="true" className={loading ? 'animate-spin' : undefined} />Refresh
        </Button>
        {streams.length > 0 && state !== 'failed' &&
          <ConfirmClear label="Clear All" title="Clear all dead stream records?" busy={actionLoading === 'clear-all-dead'}
            disabled={busy} onConfirm={onClear}>
            This removes all dead stream records across every page. Streams will no longer be marked dead.
          </ConfirmClear>}
      </div>
    </div>
    {state === 'idle' && <p className="text-sm text-muted-foreground">Select Refresh to load dead streams.</p>}
    {loading && <p role="status" className="text-sm text-muted-foreground">Loading dead streams…</p>}
    {state === 'failed' && <Alert variant="destructive">
      <AlertCircle aria-hidden="true" className="size-4" />
      <AlertTitle>Dead streams unavailable</AlertTitle>
      <AlertDescription>Select Refresh to try again.</AlertDescription>
    </Alert>}
    {state === 'ready' && !streams.length && <Alert role="status">
      <CheckCircle2 aria-hidden="true" className="size-4" />
      <AlertTitle>{total ? 'This page is empty' : 'No Dead Streams'}</AlertTitle>
      <AlertDescription>{total ? 'Return to the first page to see the remaining entries.' :
        'No streams are currently marked as dead.'}</AlertDescription>
      {total > 0 && <Button type="button" variant="outline" className="mt-2 min-h-11" onClick={() => onLoad(1)}>
        First page
      </Button>}
    </Alert>}
    {state !== 'failed' && streams.length > 0 && <div className="space-y-3" aria-busy={loading}>
      {streams.map(stream => <DeadStream key={stream.url} stream={stream} compact={compact} busy={busy}
        reviving={actionLoading === `revive-${stream.url}`} onRevive={onRevive} />)}
      <CheckerPages label="Dead streams" page={pagination.page} pages={pagination.total_pages}
        total={total} onPage={onLoad} busy={busy} />
    </div>}
  </div>
}
