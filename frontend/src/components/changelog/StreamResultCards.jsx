import { AudioHealthResult } from '@/components/AudioHealthResult.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { ProviderCheckResult } from '@/components/ProviderCheckResult.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { SilentAudioResult } from '@/components/SilentAudioResult.jsx'
import { StreamScore } from '@/components/StreamScore.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { getQualityReasonDisplay, getVisualProbeLabel } from '@/lib/quality-reason-display.js'
import { hasSilentAudioResult } from '@/lib/silent-audio.js'
import { formatDuration } from '@/lib/time-format.js'

const states = {
  completed: 'Completed', revived: 'Revived', dead: 'Dead', low_quality: 'Low quality',
  freeze: 'Frozen', blank: 'Blank', viewer_preempted: 'Interrupted', skipped: 'Skipped',
  error: 'Error', failed: 'Failed', timeout: 'Timed out', needs_recheck: 'Needs recheck',
}

function StreamStatus({ stream }) {
  const cached = stream.from_cache || stream.cached || stream.provider_limit_skipped || stream.status === 'cached'
  const state = String(stream.status || '').toLowerCase()
  const label = Object.hasOwn(states, state) ? states[state] : state.replaceAll('_', ' ')
  const failed = ['dead', 'error', 'failed', 'timeout'].includes(state)
  return <>
    {cached && <Badge variant="outline">Cached</Badge>}
    {(!cached || (state && !['completed', 'cached'].includes(state))) &&
      <Badge variant={failed ? 'destructive' : 'secondary'} className="capitalize">
        <NetworkText>{label || 'Status not recorded'}</NetworkText>
      </Badge>}
  </>
}

function StreamReason({ stream }) {
  const skip = stream.skip_reason || (stream.provider_limit_skipped && !stream.reason_detail &&
    !stream.quality_reason_detail && 'provider_capacity')
  const reason = getQualityReasonDisplay(skip ? { reason_detail: skip } : stream)
  if (reason) return <NetworkText>{reason.text}</NetworkText>
  if (stream.measurement_incomplete || stream.visual_probe_incomplete) return 'Incomplete measurement'
  if (stream.loop_detected) return 'Loop detected'
  if (stream.silent_audio_detected) return stream.silent_audio_confirmed ? 'Confirmed silent audio' : 'Silence detected'
  return <NetworkText>{stream.m3u_account || 'Provider unavailable'}</NetworkText>
}

function Detector({ stream, kind, label }) {
  if (!stream[kind + '_probe_ran']) return null
  const detected = stream[kind + '_detected']
  const duration = stream[kind + '_duration_secs']
  const inconclusive = kind !== 'loop' && (stream.visual_probe_incomplete || stream.visual_probe_completed === false)
  return <div>
    <dt className="text-muted-foreground">{label}</dt>
    <dd>{inconclusive || detected == null ? 'Inconclusive' : detected
      ? 'Detected' + (duration ? ' · ' + formatDuration(duration) : '') : 'Not detected'}</dd>
  </div>
}

function Metrics({ stream }) {
  const metrics = [
    ['Provider', stream.m3u_account], ['Resolution', [stream.resolution, stream.hdr_format].filter(Boolean).join(' ')],
    ['Framerate', stream.fps], ['Bitrate', stream.bitrate],
    ['Video / Audio', (stream.video_codec || 'N/A') + ' / ' + (stream.audio_codec || 'N/A')],
  ]
  return <div className="space-y-2 text-sm [&_summary]:min-h-11 [&_summary]:py-3">
    <dl className="grid min-w-0 grid-cols-2 gap-2">
      {metrics.map(([label, value]) => <div key={label}>
        <dt className="text-muted-foreground">{label}</dt>
        <dd><NetworkText>{value === '' ? 'N/A' : value ?? 'N/A'}</NetworkText></dd>
      </div>)}
      <div>
        <dt className="text-muted-foreground">Score</dt>
        <dd><StreamScore score={stream.score} breakdown={stream.score_breakdown} audioCodec={stream.audio_codec} /></dd>
      </div>
      <Detector stream={stream} kind="loop" label="Loop" />
      <Detector stream={stream} kind="blank" label="Blank video" />
      <Detector stream={stream} kind="freeze" label="Frozen video" />
    </dl>
    {stream.visual_probe_ran && <div>
      <p>Visual probe · <NetworkText>{getVisualProbeLabel(stream)}</NetworkText></p>
      <p className="text-xs text-muted-foreground">Requested {stream.visual_probe_requested_duration_seconds ?? '–'}s
        {' · '}Minimum {stream.visual_probe_minimum_duration_seconds ?? '–'}s
        {' · '}Effective {stream.visual_probe_duration_seconds ?? '–'}s</p>
    </div>}
    {hasSilentAudioResult(stream) && <div>Silent audio<SilentAudioResult stream={stream} /></div>}
    {stream.audio_health && <div>Audio health<AudioHealthResult stream={stream} fallback="Not measured" /></div>}
    <ProviderCheckResult stream={stream} />
  </div>
}

// Single, batch and automation checks share the recorded order, including cached and unscored rows.
export function StreamResultCards({ streams }) {
  return <ol className="min-w-0 space-y-3">
    {streams.map((stream, index) => <li key={stream.stream_id ?? index}>
      <ResultCard title={<NetworkText>{stream.stream_name || 'Stream ' + (stream.stream_id ?? index + 1)}</NetworkText>}
        status={<StreamStatus stream={stream} />} reason={<StreamReason stream={stream} />} summary="Stream details">
        <Metrics stream={stream} />
      </ResultCard>
    </li>)}
  </ol>
}
