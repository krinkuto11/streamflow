import { hasSilentAudioResult, silentAudioActions } from '@/lib/silent-audio.js'

const probeReasons = {
  no_audio_track: 'No audio track',
  incomplete: 'Incomplete probe',
  filter_error: 'Audio filter failed',
  window_too_short: 'Sample too short',
}

export function SilentAudioResult({ stream, fallback = null }) {
  if (!hasSilentAudioResult(stream)) return fallback
  const detected = stream.silent_audio_detected === true
  const result = detected
    ? (stream.silent_audio_confirmed ? 'Confirmed silent audio' : 'Silence detected')
    : stream.silent_audio_detected === false
      ? 'Silence threshold not met'
      : (probeReasons[stream.silent_audio_probe_reason] || 'Inconclusive audio check')
  const tracks = stream.silent_audio_track_count
  const metrics = [
    Number.isFinite(stream.silent_audio_ratio) && `${Math.round(stream.silent_audio_ratio * 1000) / 10}% silent`,
    Number.isFinite(stream.silent_audio_duration_secs) && `${Math.round(stream.silent_audio_duration_secs * 10) / 10}s`,
    Number.isInteger(tracks) && `${tracks} ${tracks === 1 ? 'track' : 'tracks'}`,
  ].filter(Boolean).join(' · ')
  const action = stream.silent_audio_action
  const rule = [
    stream.silent_audio_confirmation_count != null && stream.silent_audio_confirmations &&
      `${stream.silent_audio_confirmation_count}/${stream.silent_audio_confirmations} ${stream.silent_audio_confirmations === 1 ? 'confirmation' : 'confirmations'}`,
    Object.hasOwn(silentAudioActions, action) && (action === 'report_only' ? silentAudioActions[action] : `${silentAudioActions[action]} rule`),
  ].filter(Boolean).join(' · ')
  return (
    <div className="min-w-40 text-xs text-muted-foreground">
      <div className={detected ? 'font-medium text-amber-700 dark:text-amber-300' : undefined}>{result}</div>
      {metrics && <div>{metrics}</div>}
      {rule && <div>{rule}</div>}
    </div>
  )
}
