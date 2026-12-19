export const silentAudioDefaults = {
  silent_audio_check_enabled: false,
  silent_audio_noise_db: -50,
  silent_audio_min_duration_seconds: 10,
  silent_audio_ratio_threshold: 0.9,
  silent_audio_confirmations: 2,
  silent_audio_action: 'report_only',
}

export const silentAudioFields = [
  { id: 'silent_audio_noise_db', label: 'Noise threshold (dB)', min: -90, max: -20 },
  { id: 'silent_audio_min_duration_seconds', label: 'Minimum silence (seconds)', min: 1, max: 120 },
  { id: 'silent_audio_ratio_threshold', label: 'Silent share (%)', min: 1, max: 100, scale: 100, step: 'any' },
  { id: 'silent_audio_confirmations', label: 'Confirmations', min: 1, max: 10 },
]

export const silentAudioActions = {
  report_only: 'Report Only',
  demote: 'Demote',
  remove: 'Remove',
}

export function hasSilentAudioResult(stream) {
  const reason = stream.silent_audio_probe_reason
  return stream.silent_audio_probe_ran === true || stream.silent_audio_detected != null ||
    Boolean(reason && reason !== 'none' && reason !== 'disabled')
}

export function silentAudioFieldValue(settings, { id, scale = 1 }) {
  const value = settings[id]
  // Avoid floating point artifacts when showing percentages such as 29%.
  if (!Number.isFinite(value)) return ''
  return scale === 1 ? value : Number((value * scale).toPrecision(15))
}

export function isSilentAudioFieldValid(settings, field) {
  const value = silentAudioFieldValue(settings, field)
  return (field.step === 'any' || Number.isInteger(value)) && value >= field.min && value <= field.max
}

export function prepareSilentAudioSettings(settings) {
  const result = { ...silentAudioDefaults, ...settings }
  for (const field of silentAudioFields) {
    if (isSilentAudioFieldValid(result, field)) continue
    if (result.enabled && result.silent_audio_check_enabled) {
      const kind = field.step === 'any' ? 'number' : 'whole number'
      return { error: `Enter a ${kind} from ${field.min} to ${field.max} for ${field.label}.` }
    }
    // Disabling a step can hide a partially entered number.
    result[field.id] = silentAudioDefaults[field.id]
  }
  if (!Object.hasOwn(silentAudioActions, result.silent_audio_action)) result.silent_audio_action = 'report_only'
  return { settings: result }
}
