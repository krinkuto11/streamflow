import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { SilentAudioSettings } from './SilentAudioSettings.jsx'
import { prepareSilentAudioSettings, silentAudioDefaults, silentAudioFields } from '@/lib/silent-audio.js'

const active = { enabled: true, ...silentAudioDefaults, silent_audio_check_enabled: true }
const render = (overrides = {}) => renderToStaticMarkup(<SilentAudioSettings settings={{ ...active, ...overrides }} />)

describe('silent audio profile settings', () => {
  it('keeps older profiles opt-in and independent of requiring an audio track', () => {
    const { settings } = prepareSilentAudioSettings({ enabled: true, require_audio_track: true })
    expect(settings).toMatchObject({
      require_audio_track: true, silent_audio_check_enabled: false, silent_audio_action: 'report_only',
      silent_audio_noise_db: -50, silent_audio_min_duration_seconds: 10,
      silent_audio_ratio_threshold: 0.9, silent_audio_confirmations: 2,
    })
    const html = render(settings)
    expect(html).toContain('Detect silent audio')
    expect(html).toContain('aria-checked="false"')
    expect(html).not.toContain('Action on confirmed silence')
  })

  it('shows accessible controls, whole percentages and the non-destructive default', () => {
    const html = render()
    for (const field of silentAudioFields) {
      expect(html).toContain(`for="${field.id}"`)
      expect(html).toContain(`id="${field.id}"`)
    }
    expect(html).toContain('value="90"')
    expect(render({ silent_audio_ratio_threshold: 0.29 })).toContain('value="29"')
    expect(html).toContain('ranking and channel membership unchanged')
    expect(render({ silent_audio_action: 'demote' })).toContain('Stream limits still apply')
    expect(render({ silent_audio_action: 'remove' })).toContain('even when Remove Dead Streams From Channel is off')
  })

  it('retains a custom fractional percentage from the API', () => {
    const settings = { ...active, silent_audio_ratio_threshold: 0.955 }
    expect(render(settings)).toContain('value="95.5"')
    expect(prepareSilentAudioSettings(settings)).toEqual({ settings })
  })

  it.each(silentAudioFields)('checks valid input for $id', ({ id, min, max, scale = 1, step = 1 }) => {
    for (const value of [min, max]) {
      const settings = { ...active, [id]: value / scale }
      expect(prepareSilentAudioSettings(settings)).toEqual({ settings })
    }
    const invalid = ['', (min - 1) / scale, (max + 1) / scale]
    if (step === 1) invalid.push(min + 0.5)
    for (const value of invalid) {
      expect(prepareSilentAudioSettings({ ...active, [id]: value }).error).toContain('number')
    }
  })

  it('never sends a hidden empty field or an unknown action', () => {
    const { settings } = prepareSilentAudioSettings({
      ...active, enabled: false, silent_audio_noise_db: '', silent_audio_action: 'unknown',
    })
    expect(settings.silent_audio_noise_db).toBe(-50)
    expect(settings.silent_audio_action).toBe('report_only')
  })
})
