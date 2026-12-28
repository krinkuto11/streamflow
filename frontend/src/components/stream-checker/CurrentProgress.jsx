import { Badge } from '@/components/ui/badge.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Progress } from '@/components/ui/progress.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { getParallelProgressBadgeText } from '@/lib/provider-progress-display.js'
import { ChannelName, ChannelOverlap } from './ChannelOverlap.jsx'
import { ProviderProgress } from './ProviderCards.jsx'
import { StreamProgress } from './StreamProgress.jsx'

function Details({ display, status, progress, compact, primary }) {
  const {
    progressRunMode, runProfileName, runProfileSource, qualityProfileName, qualityProfileSource,
    capacityProfileName, showQualityRules,
  } = display
  const summary = progress.provider_summary || {}
  const parallel = getParallelProgressBadgeText(status, summary)
  return <>
    {primary && <h3 className="border-t pt-4 text-sm font-semibold wrap-anywhere">
      Primary channel details · <ChannelName channel={primary} />
    </h3>}
    <div className="space-y-2 wrap-anywhere">
      <div className="flex justify-between gap-2 text-sm">
        <span className="text-muted-foreground"><NetworkText>{progress.step || 'Checking'}</NetworkText></span>
        <span className="shrink-0 font-medium">{progress.percentage || 0}%</span>
      </div>
      <Progress aria-label={primary ? 'Primary channel progress' : 'Current channel progress'}
        aria-valuenow={progress.percentage || 0} value={progress.percentage || 0} className="h-2" />
      <p className="text-xs text-muted-foreground"><NetworkText>{progress.step_detail}</NetworkText></p>
    </div>

    <div className="flex flex-wrap items-center gap-2 border-b pb-2 text-sm wrap-anywhere">
      <Badge variant="outline"><NetworkText>{progress.status}</NetworkText></Badge>
      {progressRunMode && <Badge variant="secondary">
        Run Mode: <NetworkText>{progressRunMode}</NetworkText>
      </Badge>}
      {runProfileName && <Badge variant={runProfileSource === 'forced' ? 'default' : 'outline'}>
        Run Profile: <NetworkText interactive={false}>{runProfileName}</NetworkText>
      </Badge>}
      {showQualityRules && <Badge variant={qualityProfileSource === 'forced' ? 'default' : 'outline'}>
        Quality Rules: <NetworkText interactive={false}>{qualityProfileName}</NetworkText>
      </Badge>}
      {capacityProfileName && <Badge variant="outline">
        Capacity Profile: <NetworkText interactive={false}>{capacityProfileName}</NetworkText>
      </Badge>}
      {parallel && <Badge variant="secondary"><NetworkText>{parallel}</NetworkText></Badge>}
    </div>
    <ProviderProgress key={progress.channel_id} providers={progress.provider_progress || []} summary={summary} compact={compact} />
    <StreamProgress progress={progress} workerCount={status?.parallel?.max_workers} compact={compact} />
  </>
}

export function CurrentProgress({ display, view, status, progress, compact }) {
  if (view.outdated || view.paused || display.progressStale) return null
  const primary = view.overlapPrimary ?? view.overlapChannels?.[0]
  const windowVisible = view.steadyOverlap || Boolean(primary)
  if (!windowVisible && !display.showCurrentProgress) return null
  // The slot and stream grids describe the primary channel only. During a
  // transition the progress snapshot can still belong to the previous channel.
  const detailChannel = view.preflight ?? primary
  const showDetails = display.showCurrentProgress && (detailChannel
    ? String(progress.channel_id) === String(detailChannel.channel_id)
    : !windowVisible)
  return <Card>
    <CardHeader className="max-md:p-3">
      <CardTitle>Current Progress</CardTitle>
      {!windowVisible && !view.preflight && <CardDescription className="wrap-anywhere">
        <NetworkText>{progress.channel_name || 'Processing…'}</NetworkText>
      </CardDescription>}
    </CardHeader>
    <CardContent className="space-y-4 max-md:p-3 max-md:pt-0">
      <ChannelOverlap view={view} />
      {showDetails ? <Details display={display} status={status} progress={progress} compact={compact} primary={primary} />
        : <p role="status" className="text-sm text-muted-foreground">Waiting for primary channel details.</p>}
    </CardContent>
  </Card>
}
