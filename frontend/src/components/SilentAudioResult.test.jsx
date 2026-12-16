import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { SilentAudioResult } from './SilentAudioResult.jsx'

const render = stream => renderToStaticMarkup(<SilentAudioResult stream={stream} />)

describe('silent audio results', () => {
  it('preserves older and disabled checks without adding an audio outcome', () => {
    expect(render({})).toBe('')
    expect(render({ silent_audio_probe_ran: false, silent_audio_probe_reason: 'disabled' })).toBe('')
  })

  it('shows a report-only measurement without any quality failure', () => {
    const html = render({
      quality_reason_detail: 'none', silent_audio_probe_ran: true, silent_audio_detected: true,
      silent_audio_ratio: 0.965, silent_audio_duration_secs: 19.3, silent_audio_track_count: 2,
      silent_audio_confirmation_count: 1, silent_audio_confirmations: 2, silent_audio_action: 'report_only',
    })
    expect(html).toContain('Silence detected')
    expect(html).toContain('96.5% silent · 19.3s · 2 tracks')
    expect(html).toContain('1/2 confirmations · Report Only')
    expect(html).not.toContain('Confirmed')
  })

  it('shows confirmed measurements and keeps zeroes on audible samples', () => {
    expect(render({ silent_audio_detected: true, silent_audio_confirmed: true })).toContain('Confirmed silent audio')
    const html = render({ silent_audio_detected: false, silent_audio_ratio: 0, silent_audio_duration_secs: 0, silent_audio_track_count: 1 })
    expect(html).toContain('Silence threshold not met')
    expect(html).toContain('0% silent · 0s · 1 track')
  })

  it('labels removal as the configured rule even before any confirmations', () => {
    expect(render({
      silent_audio_detected: false, silent_audio_action: 'remove',
      silent_audio_confirmation_count: 0, silent_audio_confirmations: 1,
    })).toContain('0/1 confirmation · Remove rule')
  })

  it.each([
    ['no_audio_track', 'No audio track'],
    ['incomplete', 'Incomplete probe'],
    ['filter_error', 'Audio filter failed'],
    ['window_too_short', 'Sample too short'],
    ['unknown', 'Inconclusive audio check'],
  ])('does not present %s as silence', (reason, label) => {
    expect(render({ silent_audio_detected: null, silent_audio_probe_reason: reason })).toContain(label)
  })
})
