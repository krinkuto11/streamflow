import { RunCheckTimings } from '@/components/RunCheckTimings'
import { StreamScore } from '@/components/StreamScore.jsx'
import { ProviderCheckResult } from '@/components/ProviderCheckResult.jsx'
import { SilentAudioResult } from '@/components/SilentAudioResult.jsx'
import { AudioHealthResult } from '@/components/AudioHealthResult.jsx'
import { hasSilentAudioResult } from '@/lib/silent-audio.js'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { ChannelDetailsLink } from '@/components/channel-details/ChannelDetailsLink.jsx'
import { RunComparison } from '@/components/changelog/RunComparison.jsx'
import { activityQuery, compareQuery, isComparison, updateQuery } from '@/lib/changelog-filters.js'
import { useInRouterContext, useSearchParams } from 'react-router-dom'
import { useState, useCallback } from 'react'
import { useTelemetryRequest } from '@/hooks/use-telemetry-request.js'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table.jsx'
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion.jsx'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select.jsx'
import { useToast } from '@/hooks/use-toast.js'
import { changelogAPI } from '@/services/api.js'
import {
  getChangelogRunContextBadges,
  getChangelogStaleWarnings,
  getChangelogVisibilityEvents,
  getChangelogVisibilityMetrics,
} from '@/lib/changelog-run-summary.js'
import { formatDuration } from '@/lib/time-format.js'
import { TELEMETRY_DATE_RANGES } from '@/lib/telemetry-retention.js'
import { getChangelogPreflightSummary } from '@/lib/changelog-preflight-summary.js'
import { ChangelogPreflightSummary } from '@/components/ChangelogPreflightSummary.jsx'
import { getQualityReasonDisplay, getVisualProbeLabel } from '@/lib/quality-reason-display.js'
import { Loader2, CheckCircle2, AlertCircle, Activity, ChevronDown, Download, EyeOff } from 'lucide-react'

function formatTimestamp(timestamp) {
  const date = new Date(timestamp)
  const now = new Date()
  const diffMs = now - date
  const diffMins = Math.floor(diffMs / 60000)
  const diffHours = Math.floor(diffMs / 3600000)
  const diffDays = Math.floor(diffMs / 86400000)

  if (diffMins < 1) return 'Just now'
  if (diffMins < 60) return `${diffMins}m ago`
  if (diffHours < 24) return `${diffHours}h ago`
  if (diffDays < 7) return `${diffDays}d ago`

  return date.toLocaleDateString() + ' ' + date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function getActionLabel(action) {
  switch (action) {
    case 'playlist_update_match':
      return 'Playlist Update & Match'
    case 'global_check':
      return 'Global Check'
    case 'single_channel_check':
      return 'Single Channel Check'
    case 'batch_stream_check':
      return 'Batch Stream Check'
    case 'playlist_refresh':
      return 'Playlist Refresh'
    case 'streams_assigned':
      return 'Streams Assigned'
    case 'stream_check':
      return 'Stream Check'
    case 'automation_run':
      return 'Automation Run'
    default:
      return action
  }
}

function getActionIcon(action) {
  switch (action) {
    case 'playlist_update_match':
    case 'global_check':
    case 'single_channel_check':
      return <CheckCircle2 className="h-4 w-4" />
    case 'playlist_refresh':
      return <Activity className="h-4 w-4" />
    case 'automation_run':
      return <Activity className="h-4 w-4" />
    default:
      return <AlertCircle className="h-4 w-4" />
  }
}

function getActionColor(action) {
  switch (action) {
    case 'playlist_update_match':
      return 'bg-blue-500/10 text-blue-500 border-blue-500/20'
    case 'global_check':
      return 'bg-green-500/10 text-green-500 border-green-500/20'
    case 'single_channel_check':
      return 'bg-purple-500/10 text-purple-500 border-purple-500/20'
    case 'batch_stream_check':
      return 'bg-cyan-500/10 text-cyan-500 border-cyan-500/20'
    case 'playlist_refresh':
      return 'bg-orange-500/10 text-orange-500 border-orange-500/20'
    case 'automation_run':
      return 'bg-indigo-500/10 text-indigo-500 border-indigo-500/20'
    default:
      return 'bg-gray-500/10 text-gray-500 border-gray-500/20'
  }
}

function QualityReasonValue({ stream }) {
  const privateText = useNetworkText()
  const reason = getQualityReasonDisplay(stream)
  if (!reason) {
    return <span className="text-muted-foreground">-</span>
  }
  return (
    <span className="text-amber-700 dark:text-amber-300" title={privateText(reason.title)}>
      <NetworkText>{reason.text}</NetworkText>
    </span>
  )
}

function ChannelItem({ item, groupType, groupIndex, itemIndex, summaryLabel, runId }) {
  const [logoError, setLogoError] = useState(false)
  const channelLabel = item.channel_name
  const channelStats = groupType === 'check' && item.stats ?
    `Avg ${item.stats.avg_resolution || 'N/A'}, ${item.stats.avg_bitrate || 'N/A'}` :
    null
  const streamDetails = item.stats?.stream_details || []
  const hasScore = streamDetails.some(s => s.score !== undefined && s.score !== null)
  const hasVisualProbe = streamDetails.some(s => s.visual_probe_ran)
  const hasSilentAudio = streamDetails.some(hasSilentAudioResult)
  const hasAudioHealth = streamDetails.some(s => s.audio_health)
  const hasLoopProbe = streamDetails.some(s => s.loop_probe_ran)
  const hasBlankProbe = streamDetails.some(s => s.blank_probe_ran)
  const hasFreezeProbe = streamDetails.some(s => s.freeze_probe_ran)

  return (
    <AccordionItem key={itemIndex} value={`channel-${groupIndex}-${itemIndex}`}>
      <AccordionTrigger className="hover:no-underline py-2">
        <div className="flex items-center gap-2">
          {item.logo_url && !logoError && (
            <img
              src={item.logo_url}
              alt={channelLabel}
              className="w-6 h-6 object-contain"
              onError={() => setLogoError(true)}
            />
          )}
          <span className="text-sm font-medium"><NetworkText interactive={false}>{summaryLabel || channelLabel}</NetworkText></span>
          {!summaryLabel && channelStats && (
            <span className="text-xs text-muted-foreground ml-2">: {channelStats}</span>
          )}
        </div>
      </AccordionTrigger>
      <AccordionContent>
        <div className="space-y-1 pl-4">
          {!summaryLabel && item.channel_id && <ChannelDetailsLink channelId={item.channel_id} runId={runId} className="min-h-11 text-sm">Channel details</ChannelDetailsLink>}
          {groupType === 'update_match' && item.streams && (
            <ul className="list-none text-sm space-y-1">
              {item.streams.map((stream, idx) => (
                <li key={stream.id || stream.stream_id || `stream-${itemIndex}-${idx}`} className="text-muted-foreground">
                  - <NetworkText>{stream.name || stream.stream_name || `Stream ${stream.id || stream.stream_id}`}</NetworkText>
                </li>
              ))}
            </ul>
          )}

          {groupType === 'check' && streamDetails.length > 0 && (
            <div className="rounded-md border mt-2">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Stream Name</TableHead>
                    <TableHead>M3U Account</TableHead>
                    <TableHead>Resolution</TableHead>
                    <TableHead>Framerate</TableHead>
                    <TableHead>Bitrate</TableHead>
                    <TableHead>Video / Audio</TableHead>
                    <TableHead>Reason</TableHead>
                    {hasSilentAudio && <TableHead>Silent audio</TableHead>}
                    {hasAudioHealth && <TableHead>Audio health</TableHead>}
                    {hasVisualProbe && <TableHead>Visual Probe</TableHead>}
                    {hasScore && <TableHead>Score</TableHead>}
                    {hasLoopProbe && <TableHead>Loop</TableHead>}
                    {hasBlankProbe && <TableHead>Blank</TableHead>}
                    {hasFreezeProbe && <TableHead>Freeze</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {/* Keep the recorded order, including profile priorities and unscored rows. */}
                  {streamDetails
                    .map((streamDetail, idx) => (
                      <TableRow key={streamDetail.stream_id || `detail-${idx}`}>
                        <TableCell className="font-medium"><NetworkText>{streamDetail.stream_name || 'Unknown'}</NetworkText></TableCell>
                        <TableCell><NetworkText>{streamDetail.m3u_account || 'N/A'}</NetworkText></TableCell>
                        <TableCell>
                          <div className="flex items-center gap-2">
                            <span>{streamDetail.resolution || 'N/A'}</span>
                            {streamDetail.hdr_format && (
                              <Badge variant="outline" className="bg-blue-500/10 text-blue-500 border-blue-500/20 text-xs px-2 py-0 h-5">
                                {streamDetail.hdr_format}
                              </Badge>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>{streamDetail.fps || 'N/A'}</TableCell>
                        <TableCell>{streamDetail.bitrate || 'N/A'}</TableCell>
                        <TableCell>{streamDetail.video_codec || 'N/A'} / {streamDetail.audio_codec || 'N/A'}</TableCell>
                        <TableCell className="max-w-[220px] text-xs">
                          <QualityReasonValue stream={streamDetail} />
                          <ProviderCheckResult stream={streamDetail} />
                        </TableCell>
                        {hasSilentAudio && (
                          <TableCell><SilentAudioResult stream={streamDetail} fallback="-" /></TableCell>
                        )}
                        {hasAudioHealth && (
                          <TableCell><AudioHealthResult stream={streamDetail} fallback="-" /></TableCell>
                        )}
                        {hasVisualProbe && (
                          <TableCell>
                            <span
                              className={streamDetail.visual_probe_incomplete ? 'text-amber-500 text-xs' : 'text-muted-foreground text-xs'}
                              title={`Requested ${streamDetail.visual_probe_requested_duration_seconds ?? '-'}s; minimum ${streamDetail.visual_probe_minimum_duration_seconds ?? '-'}s; effective ${streamDetail.visual_probe_duration_seconds ?? '-'}s`}
                            >
                              {streamDetail.visual_probe_ran ? getVisualProbeLabel(streamDetail) : '-'}
                            </span>
                          </TableCell>
                        )}
                        {hasScore && (
                          <TableCell><StreamScore score={streamDetail.score} breakdown={streamDetail.score_breakdown} audioCodec={streamDetail.audio_codec} /></TableCell>
                        )}
                        {hasLoopProbe && (
                          <TableCell>
                            {streamDetail.loop_probe_ran ? (
                              streamDetail.loop_detected === true ? (
                                <span className="text-amber-500 font-medium text-xs">
                                  ⚠ {streamDetail.loop_duration_secs ? formatDuration(streamDetail.loop_duration_secs) : 'Loop'}
                                </span>
                              ) : streamDetail.loop_detected === false ? (
                                <span className="text-muted-foreground text-xs">✓</span>
                              ) : (
                                <span className="text-muted-foreground text-xs">—</span>
                              )
                            ) : (
                              <span className="text-muted-foreground text-xs">—</span>
                            )}
                          </TableCell>
                        )}
                        {hasBlankProbe && (
                          <TableCell>
                            {streamDetail.blank_probe_ran ? (
                              streamDetail.blank_detected === true ? (
                                <span className="text-red-500 font-medium text-xs">
                                  {streamDetail.blank_duration_secs ? formatDuration(streamDetail.blank_duration_secs) : 'Blank'}
                                </span>
                              ) : streamDetail.blank_detected === false ? (
                                <span className="text-muted-foreground text-xs">OK</span>
                              ) : (
                                <span className="text-muted-foreground text-xs">-</span>
                              )
                            ) : (
                              <span className="text-muted-foreground text-xs">-</span>
                            )}
                          </TableCell>
                        )}
                        {hasFreezeProbe && (
                          <TableCell>
                            {streamDetail.freeze_probe_ran ? (
                              streamDetail.freeze_detected === true ? (
                                <span className="text-red-500 font-medium text-xs">
                                  {streamDetail.freeze_duration_secs ? formatDuration(streamDetail.freeze_duration_secs) : 'Frozen'}
                                </span>
                              ) : streamDetail.freeze_detected === false ? (
                                <span className="text-muted-foreground text-xs">OK</span>
                              ) : (
                                <span className="text-muted-foreground text-xs">-</span>
                              )
                            ) : (
                              <span className="text-muted-foreground text-xs">-</span>
                            )}
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                </TableBody>
              </Table>
            </div>
          )}
          {groupType === 'check' && streamDetails.length === 0 && (
            <p className="text-sm text-muted-foreground">No stream results were recorded for this check.</p>
          )}
        </div>
      </AccordionContent>
    </AccordionItem>
  )
}

function getStepIcon(name) {
  switch (name.toLowerCase()) {
    case 'playlist refresh': return <Activity className="h-4 w-4" />
    case 'validation': return <AlertCircle className="h-4 w-4" />
    case 'assignment': return <CheckCircle2 className="h-4 w-4" />
    case 'quality check': return <Activity className="h-4 w-4" />
    case 'channel visibility': return <EyeOff className="h-4 w-4" />
    default: return <Activity className="h-4 w-4" />
  }
}

function getStepColor(status, name = '') {
  const stepName = name.toLowerCase()
  if (stepName === 'playlist refresh') return 'text-orange-500 bg-orange-500/5 border-orange-500/10'
  if (stepName === 'assignment') return 'text-green-500 bg-green-500/5 border-green-500/10'
  if (stepName === 'quality check') return 'text-indigo-500 bg-indigo-500/5 border-indigo-500/10'
  if (stepName === 'validation') return 'text-purple-500 bg-purple-500/5 border-purple-500/10'
  if (stepName === 'channel visibility') {
    return status === 'warning'
      ? 'text-amber-500 bg-amber-500/5 border-amber-500/10'
      : 'text-green-500 bg-green-500/5 border-green-500/10'
  }

  if (status === 'success') return 'text-green-500 bg-green-500/5 border-green-500/10'
  if (status === 'failed') return 'text-destructive bg-destructive/5 border-destructive/10'
  if (status === 'skipped') return 'text-muted-foreground bg-muted/5 border-muted/10'
  return 'text-blue-500 bg-blue-500/5 border-blue-500/10'
}

function hasStepDetails(name, details) {
  return (name === 'Validation' && details.removed_count > 0) ||
    (name === 'Assignment' && details.added_count > 0) ||
    (name === 'Playlist Refresh' && details.accounts && details.accounts.length > 0) ||
    (name === 'Channel Visibility' && details.changed) ||
    (name === 'Quality Check' && (details.dead_streams_count > 0 || details.revived_streams_count > 0 || details.skipped_streams_count > 0 || details.checked_streams?.length > 0))
}

function StepHeader({ step, isExpanded, onToggle }) {
  const { step: name, status, details } = step
  const hasDetails = hasStepDetails(name, details)

  return (
    <div
      className={`rounded-lg border transition-all ${getStepColor(status, name)} flex items-center justify-between cursor-pointer hover:bg-black/5 dark:hover:bg-white/5 transition-colors p-3 ${isExpanded ? 'ring-1 ring-current/30 shadow-inner' : ''}`}
      onClick={() => hasDetails && onToggle()}
    >
      <div className="flex items-center gap-3 font-medium">
        <div className={`p-1.5 rounded-md ${status === 'success' ? 'bg-current/10 text-current' : 'bg-muted text-muted-foreground'} border border-current/20`}>
          {getStepIcon(name)}
        </div>
        <span className="text-sm">{name}</span>
      </div>
      <div className="flex items-center gap-2">
        <Badge variant="outline" className={`${getStepColor(status, name)} border-current font-bold uppercase text-[9px] px-1.5 py-0 h-4`}>
          {status}
        </Badge>
        {hasDetails && (
          <ChevronDown className={`h-3 w-3 transition-transform duration-200 ${isExpanded ? 'rotate-180' : ''}`} />
        )}
      </div>
    </div>
  )
}

function SkippedStreams({ details }) {
  if (!(details.skipped_streams_count > 0)) return null
  // A capacity timeout can keep an old score on the ranked row. That
  // source is absent from skipped_streams but still counts as a skip.
  const rows = [
    ...(details.skipped_streams || []),
    ...(details.checked_streams || []).filter(stream => stream.provider_limit_skipped),
  ]
  return (
    <div className="text-xs space-y-1 opacity-90">
      <p className="font-semibold text-muted-foreground">Skipped Streams ({details.skipped_streams_count})</p>
      {rows.length ? (
        <ul className="list-none pl-1 space-y-1 max-h-32 overflow-y-auto pr-1 custom-scrollbar">
          {rows.map((stream, index) => {
            const reason = stream.skip_reason || stream.reason_detail
            return (
              <li key={index}>
                <div className="flex items-center gap-2">
                  <span className="truncate text-muted-foreground">
                    <NetworkText>{stream.name || stream.stream_name || `Stream ${stream.id ?? stream.stream_id}`}</NetworkText>
                  </span>
                  {reason && <QualityReasonValue stream={{ reason_detail: reason }} />}
                </div>
                {!stream.from_cache && <ProviderCheckResult stream={stream} />}
              </li>
            )
          })}
        </ul>
      ) : details.skip_reason ? (
        <QualityReasonValue stream={{ reason_detail: details.skip_reason }} />
      ) : <p>No individual skip details recorded.</p>}
    </div>
  )
}

export function StepContent({ step }) {
  const privateText = useNetworkText()
  const { step: name, details } = step
  const hasSilentAudio = Array.isArray(details.checked_streams) && details.checked_streams.some(hasSilentAudioResult)
  const hasAudioHealth = Array.isArray(details.checked_streams) && details.checked_streams.some(s => s.audio_health)

  return (
    <div className={`mt-2 p-3 rounded-lg border border-current/10 bg-black/5 dark:bg-white/5 animate-in slide-in-from-top-1 duration-200 overflow-hidden ${getStepColor(step.status, name)}`}>
      {name === 'Playlist Refresh' && details.accounts && (
        <div className="text-xs space-y-1 mt-1 opacity-90">
          <p className="font-semibold text-muted-foreground">Updated accounts:</p>
          <ul className="list-none pl-1 space-y-1">
            {details.accounts.map((acc, idx) => (
              <li key={idx} className="flex items-center gap-2">
                <div className="w-1 h-1 rounded-full bg-current opacity-40" />
                <span className="truncate"><NetworkText>{acc.name}</NetworkText></span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {name === 'Validation' && details.removed_count > 0 && (
        <div className="text-xs space-y-1 mt-1 opacity-90">
          <p className="font-semibold text-muted-foreground">Removed {details.removed_count} non-matching streams:</p>
          <div className="max-h-32 overflow-y-auto pr-1 custom-scrollbar">
            <ul className="list-none pl-1 space-y-1">
              {details.streams.map((s, idx) => (
                <li key={idx} className="flex items-center gap-2">
                  <div className="w-1 h-1 rounded-full bg-destructive/40" />
                  <span className="truncate"><NetworkText>{s.name || `Stream ${s.id}`}</NetworkText></span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {name === 'Assignment' && details.added_count > 0 && (
        <div className="text-xs space-y-1 mt-1 opacity-90">
          <p className="font-semibold text-muted-foreground">Added {details.added_count} new streams:</p>
          <div className="max-h-32 overflow-y-auto pr-1 custom-scrollbar">
            <ul className="list-none pl-1 space-y-1">
              {details.streams.map((s, idx) => (
                <li key={idx} className="flex items-center gap-2 animate-in fade-in duration-300">
                  <div className="w-1 h-1 rounded-full bg-green-500/40" />
                  <span className="truncate"><NetworkText>{s.stream_name || s.name || `Stream ${s.stream_id || s.id}`}</NetworkText></span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {name === 'Channel Visibility' && details.changed && (
        <div className="text-xs space-y-2 mt-1 opacity-90">
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant="outline"
              className={details.action === 'hidden'
                ? 'border-amber-500/60 bg-amber-500/10 text-amber-700 dark:text-amber-300'
                : 'border-green-500/60 bg-green-500/10 text-green-700 dark:text-green-300'}
            >
              {details.action === 'hidden' ? 'Hidden' : 'Restored'}
            </Badge>
            <Badge variant="secondary" className="max-w-full truncate text-xs">
              <NetworkText>{formatVisibilityReason(details.reason)}</NetworkText>
            </Badge>
          </div>
          <div className="grid grid-cols-3 gap-2 text-muted-foreground">
            <span>{details.details?.good_streams_count ?? 0} good</span>
            <span>{details.details?.dead_streams_count ?? 0} dead</span>
            <span>{details.details?.total_streams ?? 0} total</span>
          </div>
        </div>
      )}

      {name === 'Quality Check' && (
        <div className="space-y-3 mt-1">
          {details.dead_streams_count > 0 && (
            <div className="text-xs space-y-1 opacity-90">
              <p className="font-semibold text-destructive">Dead Streams ({details.dead_streams_count}):</p>
              <div className="max-h-32 overflow-y-auto pr-1 custom-scrollbar">
                <ul className="list-none pl-1 space-y-1">
                  {details.dead_streams.map((s, idx) => (
                    <li key={idx} className="flex items-center gap-2">
                      <div className="w-1 h-1 rounded-full bg-destructive" />
                      <span className="truncate text-destructive"><NetworkText>{s.name || `Stream ${s.id}`}</NetworkText></span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}

          {details.revived_streams_count > 0 && (
            <div className="text-xs space-y-1 opacity-90">
              <p className="font-semibold text-green-500">Revived Streams ({details.revived_streams_count}):</p>
              <div className="max-h-32 overflow-y-auto pr-1 custom-scrollbar">
                <ul className="list-none pl-1 space-y-1">
                  {details.revived_streams.map((s, idx) => (
                    <li key={idx} className="flex items-center gap-2">
                      <div className="w-1 h-1 rounded-full bg-green-500" />
                      <span className="truncate text-green-500"><NetworkText>{s.name || `Stream ${s.id}`}</NetworkText></span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}

          <SkippedStreams details={details} />

          {details.checked_streams && details.checked_streams.length > 0 && (
            <div className="text-xs space-y-1 opacity-90 pt-1">
              <p className="font-semibold text-muted-foreground">
                {details.checked_streams.some(s => s.from_cache || s.provider_limit_skipped)
                  ? 'Stream results' : 'Analyzed Streams'} ({details.checked_streams.length})
              </p>
              <div className="rounded-md border bg-card/50 overflow-hidden">
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent border-b border-muted/50">
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground w-[30%]">Stream Name</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">M3U</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Resolution</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Rate</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Bitrate</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Video / Audio</TableHead>
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Reason</TableHead>
                      {hasSilentAudio && (
                        <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Silent audio</TableHead>
                      )}
                      {hasAudioHealth && (
                        <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Audio health</TableHead>
                      )}
                      {details.checked_streams.some(s => s.visual_probe_ran) && (
                        <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground">Visual Probe</TableHead>
                      )}
                      <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground text-right">Score</TableHead>
                      {details.checked_streams.some(s => s.loop_probe_ran) && (
                        <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground text-right">Loop</TableHead>
                      )}
                      {details.checked_streams.some(s => s.freeze_probe_ran) && (
                        <TableHead className="h-7 text-[10px] uppercase font-bold text-muted-foreground text-right">Freeze</TableHead>
                      )}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {details.checked_streams.map((s, idx) => (
                      <TableRow key={idx} className="hover:bg-muted/30 border-b border-muted/30 last:border-0 h-8">
                        <TableCell className="py-1 font-medium truncate max-w-[150px]" title={privateText(s.stream_name)}>
                          <NetworkText>{s.stream_name || `Stream ${s.stream_id}`}</NetworkText>
                        </TableCell>
                        <TableCell className="py-1 text-muted-foreground truncate max-w-[80px]" title={privateText(s.m3u_account)}>
                          <NetworkText>{s.m3u_account || '-'}</NetworkText>
                        </TableCell>
                        <TableCell className="py-1">
                          <div className="flex items-center gap-1.5">
                            <span>{s.resolution || '-'}</span>
                            {s.hdr_format && (
                              <Badge variant="outline" className="text-[9px] px-1 py-0 h-3.5 border-blue-500/30 text-blue-500">HDR</Badge>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="py-1">
                          {s.fps || '-'}
                        </TableCell>
                        <TableCell className="py-1">
                          {s.bitrate || '-'}
                        </TableCell>
                        <TableCell className="py-1 text-muted-foreground">
                          {s.video_codec || '-'} / {s.audio_codec || '-'}
                        </TableCell>
                        <TableCell className="py-1 max-w-[220px] text-xs">
                          {(s.from_cache || s.provider_limit_skipped) && (
                            <Badge variant="outline" className="mr-1">Cached</Badge>
                          )}
                          <QualityReasonValue stream={s} />
                          <ProviderCheckResult stream={s} />
                        </TableCell>
                        {hasSilentAudio && (
                          <TableCell className="py-1"><SilentAudioResult stream={s} fallback="-" /></TableCell>
                        )}
                        {hasAudioHealth && (
                          <TableCell className="py-1"><AudioHealthResult stream={s} fallback="-" /></TableCell>
                        )}
                        {details.checked_streams.some(stream => stream.visual_probe_ran) && (
                          <TableCell className="py-1">
                            <span
                              className={s.visual_probe_incomplete ? 'text-amber-500 text-xs' : 'text-muted-foreground text-xs'}
                              title={`Requested ${s.visual_probe_requested_duration_seconds ?? '-'}s; minimum ${s.visual_probe_minimum_duration_seconds ?? '-'}s; effective ${s.visual_probe_duration_seconds ?? '-'}s`}
                            >
                              {s.visual_probe_ran ? getVisualProbeLabel(s) : '-'}
                            </span>
                          </TableCell>
                        )}
                        <TableCell className="py-1 text-right font-mono text-xs">
                          <StreamScore score={s.score} breakdown={s.score_breakdown} audioCodec={s.audio_codec} />
                        </TableCell>
                        {details.checked_streams.some(s => s.loop_probe_ran) && (
                          <TableCell className="py-1 text-right">
                            {s.loop_probe_ran ? (
                              s.loop_detected === true ? (
                                <span className="text-amber-500 font-medium text-xs">
                                  ⚠ {s.loop_duration_secs ? formatDuration(s.loop_duration_secs) : 'Loop'}
                                </span>
                              ) : s.loop_detected === false ? (
                                <span className="text-muted-foreground text-xs">✓</span>
                              ) : (
                                <span className="text-muted-foreground text-xs">—</span>
                              )
                            ) : (
                              <span className="text-muted-foreground text-xs">—</span>
                            )}
                          </TableCell>
                        )}
                        {details.checked_streams.some(s => s.freeze_probe_ran) && (
                          <TableCell className="py-1 text-right">
                            {s.freeze_probe_ran ? (
                              s.freeze_detected === true ? (
                                <span className="text-red-500 font-medium text-xs">
                                  {s.freeze_duration_secs ? `${s.freeze_duration_secs.toFixed(1)}s` : 'Frozen'}
                                </span>
                              ) : s.freeze_detected === false ? (
                                <span className="text-muted-foreground text-xs">OK</span>
                              ) : (
                                <span className="text-muted-foreground text-xs">-</span>
                              )
                            ) : (
                              <span className="text-muted-foreground text-xs">-</span>
                            )}
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function AutomationChannel({ channel, cIdx, runId }) {
  const [expandedStepIdx, setExpandedStepIdx] = useState(null)

  return (
    <div className="space-y-4 animate-in fade-in slide-in-from-left-2 duration-300" style={{ animationDelay: `${cIdx * 50}ms` }}>
      <div className="flex items-center gap-4">
        <div className="relative group">
          {channel.logo_url ? (
            <img src={channel.logo_url} alt={channel.channel_name} className="w-10 h-10 object-contain rounded-lg bg-white dark:bg-card p-1 border shadow-xs group-hover:scale-110 transition-transform" />
          ) : (
            <div className="w-10 h-10 rounded-lg bg-muted flex items-center justify-center text-xs font-bold border group-hover:scale-110 transition-transform">
              {channel.channel_name.substring(0, 2).toUpperCase()}
            </div>
          )}
          <div className="absolute -bottom-1 -right-1 w-3 h-3 bg-green-500 border-2 border-background rounded-full" />
        </div>
        <div className="flex flex-col gap-0.5">
          <ChannelDetailsLink channelId={channel.channel_id} runId={runId} className="font-bold text-base tracking-tight">
            <NetworkText interactive={false}>{channel.channel_name}</NetworkText>
          </ChannelDetailsLink>
          <div className="flex items-center gap-2">
            <Badge variant="outline" className="text-[9px] uppercase font-bold tracking-wider px-1.5 py-0 h-4 bg-primary/5 border-primary/20 text-primary/80">
              {channel.profile_name} Profile
            </Badge>
          </div>
        </div>
      </div>

      <div className="pl-0 md:pl-14 space-y-3">
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {channel.steps.map((step, sIdx) => (
            <StepHeader
              key={sIdx}
              step={step}
              isExpanded={expandedStepIdx === sIdx}
              onToggle={() => setExpandedStepIdx(expandedStepIdx === sIdx ? null : sIdx)}
            />
          ))}
        </div>

        {expandedStepIdx !== null && (
          <div className="w-full animate-in zoom-in-95 duration-200">
            <StepContent step={channel.steps[expandedStepIdx]} />
          </div>
        )}
      </div>
    </div>
  )
}

function formatVisibilityReason(reason) {
  return String(reason || 'visibility change')
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function ChannelVisibilityChanges({ events }) {
  if (!events.length) return null

  return (
    <CardContent className="border-t bg-muted/5 pt-4">
      <div className="space-y-3 rounded-lg border border-border/70 bg-background/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h4 className="text-sm font-bold">Channel Visibility Changes</h4>
            <p className="text-xs text-muted-foreground">Channels hidden or restored by this run</p>
          </div>
          <Badge variant="secondary" className="text-xs font-semibold">
            {events.length} {events.length === 1 ? 'change' : 'changes'}
          </Badge>
        </div>
        <div className="grid gap-2">
          {events.map(event => {
            const isHidden = event.action === 'hidden'
            const badgeClass = isHidden
              ? 'border-amber-500/60 bg-amber-500/10 text-amber-700 dark:text-amber-300'
              : 'border-green-500/60 bg-green-500/10 text-green-700 dark:text-green-300'
            return (
              <div key={event.key} className="flex min-w-0 flex-col gap-2 rounded-md border border-border/60 p-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex min-w-0 items-center gap-3">
                  {event.logo_url ? (
                    <img src={event.logo_url} alt={event.channel_name} className="h-8 w-8 shrink-0 rounded bg-white object-contain p-1 dark:bg-card" />
                  ) : (
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded bg-muted text-xs font-bold">
                      {String(event.channel_name || 'CH').slice(0, 2).toUpperCase()}
                    </div>
                  )}
                  <div className="min-w-0">
                    <div className="truncate text-sm font-semibold"><NetworkText>{event.channel_name}</NetworkText></div>
                    <div className="text-xs text-muted-foreground">
                      ID {event.channel_id || event.channel_ref || 'unknown'}
                    </div>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="outline" className={badgeClass}>
                    {isHidden ? 'Hidden' : 'Restored'}
                  </Badge>
                  <Badge variant="secondary" className="max-w-full truncate text-xs">
                    <NetworkText>{formatVisibilityReason(event.reason)}</NetworkText>
                  </Badge>
                  <span className="text-xs text-muted-foreground">
                    {event.good_streams_count} good / {event.dead_streams_count} dead / {event.total_streams} total
                  </span>
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </CardContent>
  )
}

export function ChangelogEntry({ entry, onExport, exportingScope, onCompare }) {
  const { timestamp, action, details, subentries } = entry
  const hasSubentries = subentries && subentries.length > 0
  const runContextBadges = getChangelogRunContextBadges(details)
  const staleWarnings = getChangelogStaleWarnings(details)
  const visibilityMetrics = getChangelogVisibilityMetrics(details)
  const visibilityEvents = getChangelogVisibilityEvents(details)
  const preflightSummary = getChangelogPreflightSummary(entry)
  const singleChannelItems = action === 'single_channel_check'
    ? (subentries || []).filter(group => group.group === 'check').flatMap(group => group.items || [])
    : null
  const singleChannelName = singleChannelItems && (
    details.channel_name || singleChannelItems[0]?.channel_name
    || (details.channel_id != null ? `Channel ${details.channel_id}` : 'Channel unavailable')
  )

  return (
    <Card className={`min-w-0 max-w-full overflow-hidden shadow-md transition-shadow hover:shadow-lg dark:bg-card/40 ${action === 'automation_run' ? 'border-2 border-blue-500 dark:border-green-500' : 'border-muted/60'}`}>
      <CardHeader className="min-w-0 pb-3 bg-muted/10">
        <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex min-w-0 items-center gap-2">
            <Badge variant="outline" className={`${getActionColor(action)} min-w-0 max-w-full whitespace-normal border-current px-2 py-0.5 font-bold leading-snug`}>
              <div className="mr-2 inline-flex shrink-0 rounded-sm bg-current/10 p-1">
                {getActionIcon(action)}
              </div>
              <span className="min-w-0 wrap-break-word text-[11px] uppercase tracking-wider">{getActionLabel(action)}</span>
            </Badge>
          </div>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {entry.id !== undefined && (
              <>
                <span className="text-xs text-muted-foreground">#{entry.id}</span>
                {onCompare && ['automation_run', 'single_channel_check', 'batch_stream_check'].includes(action) && (
                  <Button variant="outline" size="sm" onClick={() => onCompare(entry.id)}>
                    {action === 'automation_run' ? 'Compare check' : 'Filter results'}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 px-2 gap-1"
                  onClick={() => onExport?.(entry, 'all')}
                  disabled={Boolean(exportingScope)}
                  title="Export full run"
                >
                  {exportingScope === 'all' ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Download className="h-4 w-4" />
                  )}
                  <span className="text-xs">Run</span>
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 px-2 gap-1"
                  onClick={() => onExport?.(entry, 'dead')}
                  disabled={Boolean(exportingScope)}
                  title="Export dead, blank, freeze, and failed streams"
                >
                  {exportingScope === 'dead' ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Download className="h-4 w-4" />
                  )}
                  <span className="text-xs">Dead</span>
                </Button>
              </>
            )}
            <span className="rounded-md bg-muted/30 px-2 py-1 text-[11px] font-medium text-muted-foreground">{formatTimestamp(timestamp)}</span>
          </div>
        </div>

        {singleChannelItems && (
          <div className="min-w-0 space-y-1 pt-2">
            <CardTitle className="wrap-break-word text-lg leading-snug"><NetworkText>{singleChannelName}</NetworkText></CardTitle>
            {entry.id && <ChannelDetailsLink channelId={details.channel_id ?? singleChannelItems[0]?.channel_id}
              runId={entry.id} className="min-h-11 text-sm">Channel details</ChannelDetailsLink>}
            {details.program_name && <CardDescription className="wrap-break-word">{details.program_name}</CardDescription>}
          </div>
        )}

        {runContextBadges.length > 0 && (
          <div className="mt-3 flex min-w-0 flex-wrap gap-2 border-t pt-3">
            {runContextBadges.map(item => (
              <Badge
                key={item.key}
                variant="secondary"
                className="min-w-0 max-w-full justify-start gap-1 whitespace-normal text-left leading-snug"
              >
                <span className="shrink-0 text-[10px] uppercase tracking-tight text-muted-foreground">{item.label}</span>
                <span className="min-w-0 wrap-break-word font-semibold"><NetworkText>{item.value}</NetworkText></span>
              </Badge>
            ))}
          </div>
        )}

        <ChangelogPreflightSummary summary={preflightSummary} showIdentity={!singleChannelItems} />

        {staleWarnings.length > 0 && (
          <div className="mt-3 flex min-w-0 flex-wrap gap-2 border-t pt-3">
            {staleWarnings.map(item => (
              <Badge
                key={item.key}
                variant="outline"
                className="min-w-0 max-w-full justify-start gap-1 whitespace-normal border-amber-500/70 bg-amber-500/10 text-left leading-snug text-amber-700 dark:text-amber-300"
              >
                <span className="shrink-0 text-[10px] uppercase text-amber-800/80 dark:text-amber-200/80">{item.label}</span>
                <span className="min-w-0 wrap-break-word font-semibold"><NetworkText>{item.value}</NetworkText></span>
              </Badge>
            ))}
          </div>
        )}

        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mt-3 pt-3 border-t">
          {details.total_channels !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Total Channels</p>
              <p className="text-lg font-bold">{details.total_channels}</p>
            </div>
          )}
          {details.successful_checks !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Successful</p>
              <p className="text-lg font-bold text-green-500">{details.successful_checks}</p>
            </div>
          )}
          {details.failed_checks !== undefined && details.failed_checks > 0 && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Failed</p>
              <p className="text-lg font-bold text-destructive">{details.failed_checks}</p>
            </div>
          )}
          {details.total_streams !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Total Streams</p>
              <p className="text-lg font-bold">{details.total_streams}</p>
            </div>
          )}
          {details.num_streams !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Total Streams</p>
              <p className="text-lg font-bold">{details.num_streams}</p>
            </div>
          )}
          {details.streams_analyzed !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">
                {details.check_timings?.counts ? 'Streams Measured' : 'Streams Analyzed'}
              </p>
              <p className="text-lg font-bold">{details.check_timings?.counts?.measured ?? details.streams_analyzed}</p>
            </div>
          )}
          {details.dead_streams !== undefined && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Dead Streams</p>
              <p className="text-lg font-bold text-destructive">{details.dead_streams}</p>
            </div>
          )}
          {details.streams_revived !== undefined && details.streams_revived > 0 && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Revived Streams</p>
              <p className="text-lg font-bold text-green-500">{details.streams_revived}</p>
            </div>
          )}
          {visibilityMetrics.map(metric => (
            <div key={metric.key}>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">{metric.label}</p>
              <p className={`text-lg font-bold ${metric.className}`}>{metric.value}</p>
            </div>
          ))}
          {details.duration && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Duration</p>
              <p className="text-lg font-bold">{formatDuration(details.duration)}</p>
            </div>
          )}
          {details.avg_bitrate && details.avg_bitrate !== 'N/A' && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Avg Bitrate</p>
              <p className="text-lg font-bold text-blue-500">{details.avg_bitrate}</p>
            </div>
          )}
          {details.avg_resolution && details.avg_resolution !== 'N/A' && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Avg Res</p>
              <p className="text-lg font-bold">{details.avg_resolution}</p>
            </div>
          )}
          {details.avg_fps && details.avg_fps !== 'N/A' && (
            <div>
              <p className="text-[10px] text-muted-foreground uppercase tracking-tight font-bold">Avg FPS</p>
              <p className="text-lg font-bold">{details.avg_fps}</p>
            </div>
          )}
        </div>
      </CardHeader>

      <RunCheckTimings timings={details.check_timings} />
      <ChannelVisibilityChanges events={visibilityEvents} />

      {action === 'automation_run' && details.periods && (
        <CardContent className="pt-0 space-y-6 bg-muted/5">
          <div className="pt-4 px-1">
            <Accordion type="multiple" className="w-full space-y-3">
              {details.periods.map((period, pIdx) => (
                <AccordionItem key={pIdx} value={`period-${pIdx}`} className="border rounded-xl overflow-hidden bg-background shadow-xs border-muted/50">
                  <AccordionTrigger className="hover:no-underline hover:bg-muted/30 px-5 py-4 transition-colors">
                    <div className="flex min-w-0 w-full flex-col gap-3 pr-4 sm:flex-row sm:items-center sm:justify-between">
                      <div className="flex min-w-0 items-center gap-4">
                        <div className="w-10 h-10 rounded-xl bg-primary/10 flex items-center justify-center text-primary font-bold text-sm border border-primary/20">
                          {pIdx + 1}
                        </div>
                        <div className="flex min-w-0 flex-col items-start gap-0.5">
                          <span className="min-w-0 wrap-break-word text-lg font-bold tracking-tight">{period.period_name}</span>
                          <span className="text-[10px] font-bold uppercase text-muted-foreground tracking-widest opacity-70">Automation Period</span>
                        </div>
                      </div>
                      <Badge variant="secondary" className="font-bold px-3 py-1 bg-primary/10 text-primary border border-primary/20">
                        {period.channels.length} {period.channels.length === 1 ? 'Channel' : 'Channels'}
                      </Badge>
                    </div>
                  </AccordionTrigger>
                  <AccordionContent className="pt-2 px-1 pb-5">
                    <div className="space-y-6 px-4 pt-4 border-t bg-muted/10">
                      {period.channels.map((channel, cIdx) => (
                        <div key={cIdx} className="space-y-6">
                          <AutomationChannel channel={channel} cIdx={cIdx} runId={entry.id} />
                          {cIdx < period.channels.length - 1 && <div className="h-px bg-muted/40 w-full mt-6 ml-0 md:ml-14" />}
                        </div>
                      ))}
                    </div>
                  </AccordionContent>
                </AccordionItem>
              ))}
            </Accordion>
          </div>
        </CardContent>
      )}

      {action === 'streams_assigned' && details.assignments && details.assignments.length > 0 && (
        <CardContent className="pt-0">
          <Accordion type="multiple" className="w-full">
            <AccordionItem value="streams-assigned-details">
              <AccordionTrigger className="hover:no-underline font-semibold">
                <div className="flex items-center gap-2">
                  {getActionIcon(action)}
                  <span>Streams Assigned to Channels ({details.assignments.length} channels)</span>
                </div>
              </AccordionTrigger>
              <AccordionContent>
                <Accordion type="multiple" className="w-full pl-4">
                  {details.assignments.map((assignment, idx) => (
                    <AccordionItem key={idx} value={`assignment-${idx}`}>
                      <AccordionTrigger className="hover:no-underline py-2">
                        <div className="flex items-center gap-2">
                          {assignment.logo_url && (
                            <img
                              src={assignment.logo_url}
                              alt={assignment.channel_name}
                              className="w-6 h-6 object-contain"
                              onError={(e) => e.target.style.display = 'none'}
                            />
                          )}
                          <span className="text-sm font-medium"><NetworkText>{assignment.channel_name}</NetworkText></span>
                          <span className="text-xs text-muted-foreground ml-2">
                            ({assignment.stream_count} {assignment.stream_count === 1 ? 'stream' : 'streams'})
                          </span>
                        </div>
                      </AccordionTrigger>
                      <AccordionContent>
                        <div className="space-y-1 pl-4">
                          {assignment.streams && assignment.streams.length > 0 && (
                            <ul className="list-none text-sm space-y-1">
                              {assignment.streams.map((stream, streamIdx) => (
                                <li key={streamIdx} className="text-muted-foreground">
                                  - <NetworkText>{stream.name || stream.stream_name || `Stream ${stream.id || stream.stream_id}`}</NetworkText>
                                </li>
                              ))}
                              {assignment.stream_count > assignment.streams.length && (
                                <li className="text-xs text-muted-foreground italic">
                                  ... and {assignment.stream_count - assignment.streams.length} more
                                </li>
                              )}
                            </ul>
                          )}
                        </div>
                      </AccordionContent>
                    </AccordionItem>
                  ))}
                </Accordion>
                {details.has_more_channels && (
                  <p className="text-xs text-muted-foreground italic mt-2 pl-4">
                    ... and more channels (showing top {details.assignments.length} by stream count)
                  </p>
                )}
              </AccordionContent>
            </AccordionItem>
          </Accordion>
        </CardContent>
      )}

      {singleChannelItems && (
        <CardContent className="pt-0">
          <Accordion type="multiple" className="w-full">
            {singleChannelItems.map((item, itemIndex) => (
              <ChannelItem
                key={item.channel_id ?? itemIndex}
                item={item}
                runId={entry.id}
                groupType="check"
                groupIndex={0}
                itemIndex={itemIndex}
                summaryLabel={`${preflightSummary ? 'Additional stream metrics' : 'Stream results'} (${item.stats?.stream_details?.length || 0})`}
              />
            ))}
          </Accordion>
          {singleChannelItems.length === 0 && <p className="text-sm text-muted-foreground">No stream results were recorded for this check.</p>}
        </CardContent>
      )}

      {hasSubentries && !singleChannelItems && (
        <CardContent className="pt-0">
          <Accordion type="multiple" className="w-full">
            <AccordionItem value="main-reason">
              <AccordionTrigger className="hover:no-underline font-semibold">
                <div className="flex items-center gap-2">
                  {getActionIcon(action)}
                  <span>{getActionLabel(action)} Details</span>
                </div>
              </AccordionTrigger>
              <AccordionContent>
                <Accordion type="multiple" className="w-full pl-4">
                  {subentries.map((group, groupIndex) => {
                    const groupType = group.group
                    const items = group.items || []
                    const groupLabel = groupType === 'update_match' ? 'Added Streams' : 'Checked Streams'
                    const totalCount = items.reduce((sum, item) => {
                      if (groupType === 'update_match') {
                        return sum + (item.streams?.length || 0)
                      } else {
                        return sum + (item.stats?.total_streams || 0)
                      }
                    }, 0)

                    return (
                      <AccordionItem key={groupIndex} value={`group-${groupIndex}`}>
                        <AccordionTrigger className="hover:no-underline">
                          <div className="flex items-center gap-2">
                            <span className="font-medium">
                              {groupLabel}. {groupType === 'update_match' ? 'Added' : 'Checked'}: {totalCount} streams.
                            </span>
                          </div>
                        </AccordionTrigger>
                        <AccordionContent>
                          <Accordion type="multiple" className="w-full pl-4">
                            {items.map((item, itemIndex) => (
                              <ChannelItem
                                key={itemIndex}
                                item={item}
                                runId={groupType === 'check' && ['batch_stream_check', 'single_channel_check'].includes(action) ? entry.id : undefined}
                                groupType={groupType}
                                groupIndex={groupIndex}
                                itemIndex={itemIndex}
                              />
                            ))}
                          </Accordion>
                        </AccordionContent>
                      </AccordionItem>
                    )
                  })}
                </Accordion>
              </AccordionContent>
            </AccordionItem>
          </Accordion>
        </CardContent>
      )}
    </Card>
  )
}

export const initialChangelogFilters = { days: 7, action: 'all', source: 'all' }

export async function loadChangelogPage({ days, action, source }, page, signal) {
  const filters = {}
  if (action !== 'all') filters.action = action
  if (source !== 'all') filters.source = source
  const { data } = await changelogAPI.getChangelog(days, page, 10, filters, signal)
  const entries = Array.isArray(data) ? data : data?.data
  if (!Array.isArray(entries)) throw new Error('Invalid changelog response')
  return { entries, total: data.total ?? entries.length, totalPages: data.total_pages ?? 1 }
}

export default function Changelog() {
  const [local, setLocal] = useState(() => new URLSearchParams())
  return useInRouterContext() ? <ChangelogRoute /> : <ChangelogPage params={local} setParams={setLocal} />
}

function ChangelogRoute() {
  const [params, setParams] = useSearchParams()
  return <ChangelogPage params={params} setParams={setParams} />
}

function ChangelogPage({ params, setParams }) {
  if (isComparison(params)) {
    return <RunComparison params={params} update={changes => setParams(compareQuery(params, changes))}
      close={() => setParams(activityQuery(params))} />
  }
  return <ActivityHistory params={params} setParams={setParams} />
}

function ActivityHistory({ params, setParams }) {
  const page = Math.max(1, Number.parseInt(params.get('page'), 10) || 1)
  const setPage = next => setParams(updateQuery(params, { page: typeof next === 'function' ? next(page) : next }))
  const [exportingRunKey, setExportingRunKey] = useState(null)
  const { toast } = useToast()
  const days = TELEMETRY_DATE_RANGES.some(range => range.value === params.get('days')) ? Number(params.get('days')) : 7
  const actionFilter = params.get('action') || 'all'
  const sourceFilter = params.get('source') || 'all'
  const updateFilters = changes => setParams(updateQuery(params, { ...changes, page: null }))
  const loadPage = useCallback(signal => loadChangelogPage(
    { days, action: actionFilter, source: sourceFilter }, page, signal
  ), [days, actionFilter, sourceFilter, page])
  const { data, loading, failed, retry } = useTelemetryRequest(loadPage)
  const { entries = [], total = 0, totalPages = 0 } = data ?? {}

  const handleExportRun = async (entry, scope = 'all') => {
    if (!entry?.id) return
    const exportKey = `${entry.id}:${scope}`
    try {
      setExportingRunKey(exportKey)
      const response = await changelogAPI.exportRun(entry.id, { format: 'json', include_url: false, scope })
      const disposition = response.headers?.['content-disposition'] || ''
      const match = disposition.match(/filename="?([^"]+)"?/i)
      const filename = match?.[1] || `changelog-run-${entry.id}.json`
      const blob = response.data instanceof Blob
        ? response.data
        : new Blob([response.data], { type: response.headers?.['content-type'] || 'application/json' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      toast({
        title: "Export ready",
        description: `Downloaded ${filename}`
      })
    } catch (err) {
      console.error('Failed to export changelog run:', err)
      toast({
        title: "Error",
        description: err.response?.data?.error || "Failed to export changelog run",
        variant: "destructive"
      })
    } finally {
      setExportingRunKey(null)
    }
  }

  return (
    <div className="min-w-0 space-y-6 overflow-hidden">
      <div className="flex min-w-0 flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0">
          <h1 className="text-3xl font-bold tracking-tight">Changelog</h1>
          <p className="text-muted-foreground">
            View activity history and system events
          </p>
          <Button className="mt-3 min-h-11" onClick={() => setParams(compareQuery(params))}>Compare checks</Button>
        </div>

        <div className="grid w-full min-w-0 grid-cols-1 gap-3 sm:grid-cols-3 lg:flex lg:w-auto">
          <Select value={sourceFilter} onValueChange={source => updateFilters({ source })}>
            <SelectTrigger aria-label="Filter by source" className="w-full lg:w-[190px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All Sources</SelectItem>
              <SelectItem value="single_checks">Single Checks</SelectItem>
              <SelectItem value="full_runs">Full Runs</SelectItem>
              <SelectItem value="dead_revive">Dead / Revive</SelectItem>
              <SelectItem value="blank_freeze_loop">Blank / Freeze / Loop</SelectItem>
              <SelectItem value="teamarr_preflight">Teamarr Preflight</SelectItem>
            </SelectContent>
          </Select>

          <Select value={actionFilter} onValueChange={action => updateFilters({ action })}>
            <SelectTrigger aria-label="Filter by action" className="w-full lg:w-[200px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All Actions</SelectItem>
              <SelectItem value="automation_run">Automation Runs</SelectItem>
              <SelectItem value="playlist_update_match">Playlist Update & Match</SelectItem>
              <SelectItem value="global_check">Global Check</SelectItem>
              <SelectItem value="single_channel_check">Single Channel Check</SelectItem>
              <SelectItem value="batch_stream_check">Batch Stream Check</SelectItem>
              <SelectItem value="playlist_refresh">Playlist Refresh</SelectItem>
              <SelectItem value="streams_assigned">Streams Assigned</SelectItem>
              <SelectItem value="stream_check">Stream Check</SelectItem>
            </SelectContent>
          </Select>

          <Select value={days.toString()} onValueChange={value => updateFilters({ days: Number(value) })}>
            <SelectTrigger aria-label="Date range" className="w-full lg:w-[150px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {TELEMETRY_DATE_RANGES.map((range) => (
                <SelectItem key={range.value} value={range.value}>{range.label}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 text-sm text-muted-foreground">
        <span role="status">{loading ? 'Loading activity…' : !failed && `${total} ${total === 1 ? 'entry' : 'entries'}`}</span>
        <Button size="sm" variant="outline" onClick={() => updateFilters(initialChangelogFilters)}>
          Reset filters
        </Button>
      </div>
      {failed ? (
        <div role="alert" className="flex items-center justify-center gap-3 py-8">
          Could not load the changelog.
          <Button variant="outline" onClick={retry}>Try again</Button>
        </div>
      ) : loading ? (
        <Card>
          <CardContent className="flex items-center justify-center py-12">
            <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
          </CardContent>
        </Card>
      ) : entries.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12">
            <Activity className="h-12 w-12 text-muted-foreground mb-4" />
            <p className="text-muted-foreground">
              {page > 1 ? 'This page is no longer available.' : 'No entries match the selected filters.'}
            </p>
            {page > 1 && <Button variant="outline" onClick={() => setPage(1)}>First page</Button>}
          </CardContent>
        </Card>
      ) : (
        <div className="min-w-0 space-y-4">
          {entries.map((entry, index) => (
            <ChangelogEntry
              key={entry.id ?? index}
              entry={entry}
              onExport={handleExportRun}
              onCompare={run_id => setParams(compareQuery(params, { run_id }))}
              exportingScope={
                exportingRunKey?.startsWith(`${entry.id}:`)
                  ? exportingRunKey.split(':')[1]
                  : null
              }
            />
          ))}

          {/* Pagination Controls */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between pt-4 border-t border-muted">
              <span className="text-sm text-muted-foreground">
                Page {page} of {totalPages}
              </span>
              <div className="flex gap-2">
                <button
                  onClick={() => setPage(p => Math.max(1, p - 1))}
                  disabled={page === 1 || loading}
                  className="px-4 py-2 text-sm font-medium rounded-md border text-muted-foreground bg-background hover:bg-muted disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                >
                  Previous
                </button>
                <button
                  onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                  disabled={page >= totalPages || loading}
                  className="px-4 py-2 text-sm font-medium rounded-md border text-muted-foreground bg-background hover:bg-muted disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
