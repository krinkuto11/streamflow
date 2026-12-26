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
      <table className="w-full text-right tabular-nums">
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
      <p className="font-medium">Final score {row.score?.toFixed(2)}</p>
    </>}
    {[...row.notes, ...row.missing].map(key => <p key={key} className="text-muted-foreground">{words(key)}</p>)}
  </div>
}

function Order({ result, title }) {
  const top = result.order?.[0]
  const winner = result.rows.find(row => row.stream_id === top)
  const message = {
    disabled: 'Quality checking disabled.',
    mismatch: 'The available inputs cannot reproduce this decision. Only the recorded order is reliable.',
    incomplete: 'Insufficient evidence for a ranking. Check missing measurements, skipped tests or unresolved ties.',
  }[result.status]
  return <div className="min-w-0 space-y-1 rounded-md bg-muted/50 p-2 text-xs">
    <h5 className="text-sm font-semibold">{title}{result.profile_id ? ' · Profile #' + result.profile_id : ''}</h5>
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
  const beforeTitle = preview && saved ? 'Saved' : 'Recorded'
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
      {after && <Order result={after} title="Draft" />}
    </div>
    <div className="divide-y">
      {ordered.map(sid => {
        const stream = byId.get(sid)
        if (!stream) return null
        const old = before?.rows.find(row => row.stream_id === sid)
        const next = after?.rows.find(row => row.stream_id === sid)
        return <details key={sid} className="py-2">
          <summary className="cursor-pointer">
            <span className="font-medium"><NetworkText interactive={false}>{stream.name || 'Source'}</NetworkText> (#{sid})</span>
            {stream.account_id && <span> · Account #{stream.account_id}</span>}
            <span className="mt-1 flex flex-wrap gap-x-4 text-xs tabular-nums">
              <Overview result={before} row={old} id={sid} title={beforeTitle} />
              <Overview result={after} row={next} id={sid} title="Draft" />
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
              {next && <div><h5 className="font-medium">Draft</h5><Decision stream={stream} row={next} result={after} /></div>}
            </div>
          </div>
        </details>
      })}
    </div>
  </article>
}
