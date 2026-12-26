import { preflightOrderLabels } from '@/lib/preflight-stream-details.js'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'

const reasons = {
  quality_check: 'Passed quality checks take priority',
  playlist: 'Playlist priority',
  resolution: 'Higher resolution tier',
  score: 'Higher quality score',
  previous_order: 'Exact tie. Previous assignment order decides',
  silent_audio: 'Confirmed silence moves a stream behind other fallbacks',
  only_selected: 'Only scored source selected',
  removed: 'Excluded by removal policy',
  profile_limit: 'Outside the stream or provider limit',
  historical_bitrate: 'Bitrate points use the previous measurement',
  cached: 'Saved measurement reused',
  loop_not_eligible: 'Outside loop test selection',
  silence_settings_changed: 'Changed silence settings require a fresh measurement',
  unknown_tie_order: 'Original order unavailable for this tie',
}
const words = key => reasons[key] || key?.replaceAll('_', ' ')
const number = value => Number.isFinite(value) ? Number(value.toFixed(5)) : '—'
const measured = (value, units = '') => value == null ? '—' : value + units
const formatTime = timestamp => new Date(timestamp).toLocaleString()

function Measurements({ stream }) {
  const data = stream.sample
  if (!data) return <p>{stream.protected ? 'Viewer protected. Position preserved.'
    : stream.custom ? 'Preserved custom source.' : 'No measurement for this source.'}</p>
  return <div className="space-y-1 text-xs text-muted-foreground">
    <p>{measured(data.resolution)} · {measured(data.fps, ' fps')} · {measured(data.bitrate_kbps, ' kbps')} ·{' '}
      {measured(data.video_codec)} · HDR {data.hdr_format || 'unreported'} · Audio {data.audio_stream_present === false
        ? 'absent' : measured(data.audio_codec)}</p>
    <p>{['blank', 'freeze', 'silent_audio', 'loop'].map(field => {
      const outcome = data[field + '_detected']
      const value = typeof outcome !== 'boolean' || data[field + '_probe_ran'] === false
        ? 'untested' : outcome ? 'detected' : 'clear'
      return <span key={field} className="mr-3 inline-block">{field === 'silent_audio' ? 'Silence' : field} {value}</span>
    })}</p>
    {data.silent_audio_confirmation_count != null && <p>Silence confirmations {data.silent_audio_confirmation_count}
      {data.silent_audio_ratio != null && ' · silent share ' + number(data.silent_audio_ratio * 100) + '%'}</p>}
    {data.scoring_bitrate_kbps != null && <p>Previous bitrate {data.scoring_bitrate_kbps} kbps</p>}
    {data.startup_time_ms != null && <p>Startup {data.startup_time_ms} ms</p>}
    {data.stability != null && <p>Playback stability {number(data.stability * 100)}%</p>}
    {data.ffmpeg_duration && <p>Measured {measured(data.elapsed_time, ' s')} · Requested {data.ffmpeg_duration} s</p>}
    {stream.measured_at && <p>Stats updated {formatTime(stream.measured_at)}</p>}
  </div>
}

const reliabilityStates = {
  eligible: 'History applied',
  insufficient: 'Too few measured checks',
  unavailable: 'History unavailable',
  unverified: 'Unverified source identity',
  identity_changed: 'Source identity changed',
  no_measurement: 'No new complete measurement',
  event: 'Possible event placeholder or scheduled event',
  outage: 'Possible outage',
  failed: 'Already failed quality checks',
}

function ReliabilityEvidence({ value }) {
  if (!value) return null
  const coverage = value.first && value.last
    ? formatTime(value.first * 1000) + ' – ' + formatTime(value.last * 1000) : 'No eligible period'
  return <div className="my-1 space-y-1 rounded bg-muted/50 p-2">
    <p className="font-medium">Reliability · {reliabilityStates[value.state]} · −{value.deduction.toFixed(2)}</p>
    <p>{value.issues || 0} defects in {value.checks || 0} checks · minimum {value.minimum} · maximum {number(value.weight * 100)}%</p>
    <p>{coverage} · {value.reports || 0} reports{value.capped && ' (limit reached)'}</p>
    {value.risk != null && <p>Deduction before rounding · {number(value.before)} × {number(value.weight)} × {number(value.risk)}</p>}
    <p>Excluded · {value.unchecked || 0} unmeasured · {value.outages || 0} possible outages · {value.events || 0} possible event placeholders</p>
    {value.playback_separate ? <p>Playback Stability already scored separately.</p> : <>
      <p>Playback · {value.playback_samples || 0} samples in {number(value.playback_seconds || 0)} s</p>
      {value.playback_used ? <p>Equal blend of defect rate and playback instability
        ({number((1 - value.playback_score) * 100)}%).</p> : <p>Playback not applied. Requires 600 s and 60 samples.</p>}
    </>}
  </div>
}

function Decision({ row, result, stream }) {
  if (!row) return null
  const { trace, thresholds } = row
  return <div className="min-w-0 space-y-1 text-xs">
    <p className="font-medium">{words(row.decided_by)}{row.compared_to && ' · compared with #' + row.compared_to}
      {row.decided_by === 'score' && row.score_gap != null && ' · gap ' + row.score_gap.toFixed(2)}</p>
    {row.reason && <p>Outcome · {words(row.reason)}</p>}
    <p className="text-muted-foreground">{row.provider_mode} provider checks
      {thresholds.min_resolution_height && ' · minimum ' + thresholds.min_resolution_height + 'p'}
      {thresholds.min_bitrate_kbps && ' · minimum ' + thresholds.min_bitrate_kbps + ' kbps'}
      {thresholds.min_fps && ' · minimum ' + thresholds.min_fps + ' fps'}
      {thresholds.require_audio_track && ' · audio required'}
      {thresholds.treat_blank_as_dead && ' · reject blank'}
      {thresholds.treat_freeze_as_dead && ' · reject freeze'}
      {row.silence_action && ' · silence ' + words(row.silence_action) + ' after ' + row.confirmations + ' confirmations'}
      {' · '}{thresholds.minimum_probe_completion_percent}% minimum probe completion
    </p>
    {row.failed ? <p>Quality check failed. The checker awards zero.</p> : trace.contributions && !row.missing.length &&
      result.status !== 'mismatch' && <>
      <table className="w-full text-right tabular-nums max-md:table-fixed max-md:wrap-anywhere">
        <caption className="sr-only">Quality score for stream #{stream.stream_id}</caption>
        <thead><tr><th className="text-left">Metric</th><th>Weight</th><th>Points</th></tr></thead>
        <tbody>{Object.entries(trace.contributions).map(([field, value]) => <tr key={field}>
          <th scope="row" className="text-left font-normal capitalize">{field}</th>
          <td>{field === 'audio' ? 'Bonus' : number(trace.weights[field])}</td><td>{number(value)}</td>
        </tr>)}</tbody>
      </table>
      <p>Targets {trace.bitrate_target} kbps · {trace.fps_target} fps · Prefer {trace.prefer_h265 ? 'HEVC' : 'H.264'}
        {result.weights?.score_av1 && ' · full AV1 points'}</p>
      <p>Total {number(trace.total)}</p>
      {result.weights?.use_playback_stability && <p>Playback stability ({result.weights.playback_stability_weight ?? 0.15})
        {' −'}{number(trace.playback_deduction)}</p>}
      {trace.startup_target && <p>Startup beyond {trace.startup_target} ms −{number(trace.startup_deduction)}</p>}
      <p>Rounded quality {trace.rounded.toFixed(2)}</p>
      {trace.loop_deduction != null && <p>Loop deduction −{number(trace.loop_deduction)}</p>}
      {row.reliability && <p>Before reliability {number(row.reliability.before)}</p>}
      <p className="font-medium">Final score {row.score?.toFixed(2)}</p>
    </>}
    <ReliabilityEvidence value={row.reliability} />
    {[...row.notes, ...row.missing].map(key => <p key={key} className="text-muted-foreground">{words(key)}</p>)}
  </div>
}

function Order({ result, title }) {
  const top = result.order?.[0]
  const winner = result.rows.find(row => row.stream_id === top)
  const reliability = result.rows.filter(row => row.reliability)
  const message = {
    disabled: 'Quality checking disabled.',
    mismatch: 'The available inputs cannot reproduce this decision. Only the recorded order is reliable.',
    incomplete: 'Insufficient evidence for a ranking. Check missing measurements, skipped tests or unresolved ties.',
  }[result.status]
  return <div className="min-w-0 space-y-1 rounded-md bg-muted/50 p-2 text-xs">
    <h5 className="text-sm font-semibold">{title}{result.profile_id ? ' · Profile #' + result.profile_id : ''}</h5>
    {!!reliability.length && <p>Reliability evidence for {reliability.filter(row => row.reliability.state === 'eligible').length}
      {' of '}{reliability.length} candidates. Expand a source for coverage.</p>}
    {message ? <p>{message}</p> : <>
      <p className="text-sm font-medium">{result.order.length ? result.order.map(id => '#' + id).join(' → ') : 'No selected streams'}</p>
      {top && <p>First slot · {winner ? words(winner.decided_by) : 'Preserved assignment'}
        {winner?.compared_to && ' against #' + winner.compared_to}</p>}
    </>}
    {result.mode && <p>{preflightOrderLabels[result.mode]}
      {!!result.priority.length && !['equal', 'quality'].includes(result.mode) && ' · Accounts ' + result.priority.join(' → ')}
      {' · '}Limit {result.limit || 'off'} · Per provider {result.provider_limit || 'off'}
      {' · '}Remove failed {result.remove_dead ? 'on' : 'off'}</p>}
  </div>
}

function Overview({ result, row, id, title }) {
  if (!result) return null
  const rank = result.order?.indexOf(id) ?? -1
  return <span>{title} {rank >= 0 ? '#' + (rank + 1) : result.order ? 'excluded' : 'unranked'}
    {row?.score != null && ' · ' + row.score.toFixed(2)}</span>
}

export function ScoreReport({ channel, preview = false, saved = false }) {
  const { channel_id: id, before, after, streams, source, timestamp, run_id: runId } = channel
  const beforeTitle = channel.reliability_preview ? 'Reliability off' : preview && saved ? 'Saved' : 'Recorded'
  const afterTitle = channel.reliability_preview ? 'Reliability on' : 'Draft'
  const byId = new Map(streams.map(stream => [stream.stream_id, stream]))
  const ordered = [...new Set([...(after?.order || before?.order || []), ...byId.keys()])]
  const columns = before && after ? 'grid gap-3 md:grid-cols-2' : 'grid gap-2'
  return <article className="min-w-0 space-y-3 rounded-md border bg-background p-3 text-sm wrap-anywhere">
    <header>
      <h4 className="font-medium"><NetworkText>{channel.name || 'Channel'}</NetworkText> (#{id})</h4>
      {runId && <p className="text-xs text-muted-foreground">Run #{runId}{timestamp && ' · ' + formatTime(timestamp)}</p>}
    </header>
    {source === 'unavailable' && <p>No saved measurements for this channel and run.</p>}
    {source === 'legacy' && <p>This run predates exact scoring inputs. Only recorded outcomes are available.</p>}
    {source === 'inventory' && <p>Current local inventory only. Measurements can come from different checks.
      The original order, viewer state and recovery history are unavailable.</p>}
    {source === 'run' && preview && <p className="text-xs">Both profiles use the saved run’s candidates and measurements.
      Probe timing, matching and viewer activity are held fixed.</p>}
    {channel.recorded_order && (before?.status !== 'ok' || (preview && saved)) &&
      <p>Recorded order · {channel.recorded_order.map(sid => '#' + sid).join(' → ') || 'Empty'}</p>}
    <div className={columns}>
      {before && <Order result={before} title={beforeTitle} />}
      {after && <Order result={after} title={afterTitle} />}
    </div>
    <div className="divide-y">
      {ordered.map(sid => {
        const stream = byId.get(sid)
        if (!stream) return null
        const old = before?.rows.find(row => row.stream_id === sid)
        const next = after?.rows.find(row => row.stream_id === sid)
        return <details key={sid} className="py-2">
          <summary className="cursor-pointer focus-visible:outline-ring max-md:min-h-11">
            <span className="font-medium"><NetworkText interactive={false}>{stream.name || 'Source'}</NetworkText> (#{sid})</span>
            {stream.account_id && <span> · Account #{stream.account_id}</span>}
            <span className="mt-1 flex flex-wrap gap-x-4 text-xs tabular-nums">
              <Overview result={before} row={old} id={sid} title={beforeTitle} />
              <Overview result={after} row={next} id={sid} title={afterTitle} />
              {source === 'legacy' && <span>{stream.outcomes?.join(', ')} · Score {number(stream.sample?.score)}</span>}
            </span>
          </summary>
          <div className="space-y-3 pt-2">
            <Measurements stream={stream} />
            {source === 'legacy' && stream.contributions && <p className="text-xs">
              {Object.entries(stream.contributions).map(([name, value]) => name + ' ' + number(value)).join(' · ')}
            </p>}
            <div className={columns}>
              {old && <div><h5 className="font-medium">{beforeTitle}</h5><Decision stream={stream} row={old} result={before} /></div>}
              {next && <div><h5 className="font-medium">{afterTitle}</h5><Decision stream={stream} row={next} result={after} /></div>}
            </div>
          </div>
        </details>
      })}
    </div>
  </article>
}
