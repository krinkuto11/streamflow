import { AudioHealthResult } from '@/components/AudioHealthResult.jsx'
import { VirtualStreamRows } from '@/components/VirtualStreamRows.jsx'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { ProviderCheckResult } from '@/components/ProviderCheckResult.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { SilentAudioResult } from '@/components/SilentAudioResult.jsx'
import { StreamCountdown } from '@/components/StreamCountdown.jsx'
import { StreamScore } from '@/components/StreamScore.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { getIncompleteBitrateBadgeLabel, getQualityReasonDisplay } from '@/lib/quality-reason-display.js'
import { formatDuration } from '@/lib/time-format.js'
import { PagedCards } from './CheckerActions.jsx'

const measured = ['completed', 'incomplete_bitrate', 'loop_detected', 'low_quality', 'dead', 'blank', 'freeze']
const scored = ['completed', 'incomplete_bitrate', 'loop_detected']

function streamDisplay(stream) {
  return {
    active: stream.status === 'checking' || stream.status === 'probing',
    reason: getQualityReasonDisplay(stream),
    measured: measured.includes(stream.status),
    scored: scored.includes(stream.status),
    profile: [
      stream.reserved_profile_name ? `Profile: ${stream.reserved_profile_name}` : null,
      stream.reserved_profile_id != null ? `ID: ${stream.reserved_profile_id}` : null,
      stream.reserved_profile_limit != null ? `Limit: ${stream.reserved_profile_limit || 'unlimited'}` : null,
    ].filter(Boolean).join(' · '),
  }
}

const statuses = {
  pending: 'Pending', checking: 'Checking', rechecking_bitrate: 'Bitrate Recheck',
  waiting_provider_limit: 'Waiting', viewer_preempted: 'Preempted', provider_limit_wait_timeout: 'Skipped',
  completed: 'Completed', error: 'Error', dead: 'Dead', blank: 'Blank', freeze: 'Frozen',
  probing: 'Probing', low_quality: 'Low Quality',
}
const waiting = 'border-amber-500/40 bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
const interrupted = 'border-cyan-500/40 bg-cyan-100 text-cyan-800 dark:bg-cyan-900/30 dark:text-cyan-300'
const colors = {
  checking: 'bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-300',
  rechecking_bitrate: interrupted, viewer_preempted: interrupted, waiting_provider_limit: waiting,
  incomplete_bitrate: waiting, probing: waiting,
  completed: 'bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400',
  low_quality: 'bg-orange-100 text-orange-800 dark:bg-orange-900/30 dark:text-orange-400',
}

function StreamStatus({ stream }) {
  const { status } = stream
  const failed = ['error', 'dead', 'blank', 'freeze', 'loop_detected'].includes(status)
  let label = statuses[status] || 'Unknown'
  if (status === 'incomplete_bitrate') label = getIncompleteBitrateBadgeLabel(stream)
  if (status === 'loop_detected') label = stream.loop_duration_secs
    ? `${formatDuration(stream.loop_duration_secs)} Loop Found` : 'Loop Found'
  return <Badge variant={failed ? 'destructive' : 'outline'}
    className={`max-w-full md:text-[10px] ${colors[status] || ''}`}>{label}</Badge>
}

function StreamDiagnostics({ stream, active }) {
  return <>
    <ProviderCheckResult stream={stream} />
    {!active && stream.status !== 'rechecking_bitrate' && <>
      <SilentAudioResult stream={stream} />
      <AudioHealthResult stream={stream} />
    </>}
  </>
}

function StreamCard({ stream, duration }) {
  const display = streamDisplay(stream)
  const target = stream.provider_check?.duration_s ?? duration
  return <ResultCard
    title={<NetworkText>{stream.name || `Stream ${stream.id}`}</NetworkText>}
    status={<>
      <StreamStatus stream={stream} />
      {display.active && stream.started_at && target > 0 && <span role="timer" aria-label="Estimated time remaining">
        <StreamCountdown active startedAt={stream.started_at} duration={target} />
      </span>}
    </>}
    reason={<>
      {display.reason && <p className="font-medium text-foreground"><NetworkText>{display.reason.text}</NetworkText></p>}
      <p className="text-xs"><NetworkText>{stream.m3u_account || 'Unknown account'}</NetworkText>
        {display.scored && Number.isFinite(stream.score) && <span> · Score {stream.score.toFixed(2)}</span>}
      </p>
    </>}
    className="[&_summary]:min-h-11 [&_summary]:py-2 [&_summary]:focus-visible:outline-ring"
    summary="Stream details">
    <p className="text-xs">Stream ID {stream.id ?? 'N/A'}</p>
    {display.profile && <p className="text-xs"><NetworkText>{display.profile}</NetworkText></p>}
    {display.measured && <div>
      <p>{stream.video_codec || 'N/A'} / {stream.audio_codec || 'N/A'} · {stream.fps || 'N/A'} fps</p>
      <p>{stream.resolution || 'Unknown resolution'}
        {stream.bitrate > 0 && ` · ${Math.round(stream.bitrate)} kbps`}
        {stream.hdr_format && stream.hdr_format !== 'SDR' && ' · HDR'}
      </p>
    </div>}
    {display.scored && stream.score_breakdown?.contributions &&
      <div className="flex items-baseline gap-2 text-sm">Score
        <StreamScore score={stream.score} breakdown={stream.score_breakdown} audioCodec={stream.audio_codec} />
      </div>}
    <StreamDiagnostics stream={stream} active={display.active} />
  </ResultCard>
}

export function StreamProgress({ progress, compact, workerCount }) {
  const privateText = useNetworkText()
  if (!progress?.streams_detail?.length) return null
  // Phase-aware sort: loop testing phase floats probing streams to top;
  // normal analysis phase floats completed streams to top by score.
  const isLoopPhase = progress.step === 'Loop testing'
  const STATUS_ORDER = isLoopPhase
    ? { probing: 0, loop_detected: 1, completed: 2, incomplete_bitrate: 3, rechecking_bitrate: 4, checking: 5, pending: 6, error: 7, low_quality: 8, blank: 9, freeze: 10, dead: 11 }
    : { checking: 0, rechecking_bitrate: 1, waiting_provider_limit: 2, pending: 3, completed: 4, incomplete_bitrate: 5, viewer_preempted: 6, provider_limit_wait_timeout: 7, error: 8, low_quality: 9, blank: 10, freeze: 11, dead: 12 }

  // Dynamic height: sized to min(max_workers, stream count), floor 6 rows
  const maxWorkers = workerCount || 6
  const ROW_HEIGHT = 44   // px — double-line completed rows are taller
  const HEADER_HEIGHT = 32
  const visibleRows = Math.max(6, Math.min(maxWorkers, progress.streams_detail.length))
  const tableMaxHeight = visibleRows * ROW_HEIGHT + HEADER_HEIGHT

  const sortedStreams = [...progress.streams_detail].sort((a, b) => {
    const oa = STATUS_ORDER[a.status] ?? 99
    const ob = STATUS_ORDER[b.status] ?? 99
    if (oa !== ob) return oa - ob
    const sa = a.score != null ? a.score : -Infinity
    const sb = b.score != null ? b.score : -Infinity
    return sb - sa
  })

  return (
    <div className="mt-4">
      <h4 className="mb-2 text-sm font-semibold">Stream Progress Tracking</h4>
      {compact ? <PagedCards key={progress.channel_id} items={sortedStreams} label="Stream progress">
        {stream => <StreamCard stream={stream} key={stream.id} duration={progress.stream_duration} />}
      </PagedCards> :
      <div className="hidden w-full overflow-auto rounded-md border md:block" style={{ maxHeight: `${tableMaxHeight}px` }}>
        <table aria-label="Stream Progress Tracking" className="w-full min-w-[800px] text-sm text-left table-fixed" aria-rowcount={sortedStreams.length + 1}>
          <colgroup>{[28, 16, 18, 12, 18, 8].map((width, index) => <col key={index} style={{ width: `${width}%` }} />)}</colgroup>
          <thead className="bg-muted sticky top-0 z-10 text-xs text-muted-foreground uppercase h-8">
            <tr>
              <th className="px-3 py-1 font-medium">Stream</th>
              <th className="px-3 py-1 font-medium">Account</th>
              <th className="px-3 py-1 font-medium text-center">Status</th>
              <th className="px-3 py-1 font-medium text-right">Countdown</th>
              <th className="px-3 py-1 font-medium text-right">Specs</th>
              <th className="px-3 py-1 font-medium text-right">Score</th>
            </tr>
          </thead>
          <VirtualStreamRows items={sortedStreams} renderRow={(stream) => {
              const { active: isActive, reason: qualityReason, measured: showMeasuredSpecs,
                profile: reservedProfileTitle, scored } = streamDisplay(stream)

              return (
                <tr key={stream.id} className="hover:bg-muted/50 transition-colors bg-card">
                  <td className="px-3 py-1.5 align-middle">
                    <div className="font-medium max-w-[200px] truncate" title={privateText(stream.name)}>
                      <NetworkText>{stream.name}</NetworkText>
                    </div>
                    {qualityReason && (
                      <div className="max-w-[200px] truncate text-[10px] text-muted-foreground" title={privateText(qualityReason.title)}>
                        <NetworkText>{qualityReason.text}</NetworkText>
                      </div>
                    )}
                    <StreamDiagnostics stream={stream} active={isActive} />
                  </td>
                  <td className="px-3 py-1.5 align-middle">
                    <div className="text-xs text-muted-foreground max-w-[150px] truncate" title={privateText(stream.m3u_account)}>
                      <NetworkText>{stream.m3u_account}</NetworkText>
                    </div>
                    {stream.reserved_profile_name && (
                      <div
                        className="text-[10px] text-muted-foreground/80 max-w-[150px] truncate"
                        title={privateText(reservedProfileTitle)}
                      >
                        {privateText(stream.reserved_profile_name)}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-1.5 align-middle text-center">
                    <StreamStatus stream={stream} />
                    {qualityReason && ['incomplete_bitrate', 'low_quality'].includes(stream.status) && (
                      <div className="truncate text-[10px] text-muted-foreground" title={privateText(qualityReason.title)}>
                        <NetworkText>{qualityReason.text}</NetworkText>
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-1.5 align-middle text-right">
                    <StreamCountdown active={isActive} startedAt={stream.started_at} duration={stream.provider_check?.duration_s ?? progress.stream_duration} />
                  </td>
                  <td className="px-3 py-1.5 align-middle text-right text-xs text-muted-foreground whitespace-nowrap">
                    {showMeasuredSpecs ? (
                      <div className="flex flex-col items-end gap-0.5">
                        <span>{stream.video_codec || 'N/A'} / {stream.audio_codec || 'N/A'} • <span className="text-foreground">{stream.fps || 0} fps </span></span>
                        {(stream.resolution || stream.bitrate) && (
                          <span className="text-[10px] text-muted-foreground/80">
                            {stream.resolution || 'Unknown'} {stream.bitrate ? `• ${Math.round(stream.bitrate)} kbps` : ''}
                            {stream.hdr_format && stream.hdr_format !== 'SDR' && (
                              <Badge variant="outline" className="ml-1 px-1 py-0 text-[8px] h-3 border-amber-500/30 text-amber-600 dark:text-amber-400">HDR</Badge>
                            )}
                          </span>
                        )}
                      </div>
                    ) : '-'}
                  </td>
                  <td className="px-3 py-1.5 align-middle text-right text-xs font-mono">
                    {scored ? <StreamScore score={stream.score} breakdown={stream.score_breakdown} audioCodec={stream.audio_codec} /> : '-'}
                  </td>
                </tr>
              )
            }} />
        </table>
      </div>}
    </div>
  )
}
