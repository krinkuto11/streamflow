import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { AudioHealthResult } from './AudioHealthResult.jsx'
import { AudioHealthSettings } from './AudioHealthSettings.jsx'

const settings = overrides => renderToStaticMarkup(<AudioHealthSettings settings={overrides} />)
const result = (report, stream = {}) => renderToStaticMarkup(
  <AudioHealthResult stream={{ audio_health: report, ...stream }} fallback="-" />,
)

describe('audio health profile settings', () => {
  it('keeps existing profiles off and independent of silence detection', () => {
    const html = settings({ silent_audio_check_enabled: true, require_audio_track: true })
    expect(html).toContain('Audio health')
    expect(html).toContain('aria-checked="false"')
    expect(html).toContain('Report Only')
    expect(html).not.toContain('Integrated loudness')
  })

  it('enables two diagnostics under the switch and leaves LUFS optional', () => {
    const html = settings({ audio_health_enabled: true })
    expect(html).toContain('One-sided stereo silence')
    expect(html).toContain('Mean and peak levels')
    expect(html).toContain('Integrated loudness (LUFS)')
    expect(html.match(/aria-checked="true"/g)).toHaveLength(3)
    expect(html.match(/aria-checked="false"/g)).toHaveLength(1)
    expect(settings({
      audio_health_enabled: true, audio_health_stereo_enabled: false,
      audio_health_levels_enabled: false, audio_health_lufs_enabled: false,
    })).toContain('No audio health checks selected')
  })
})

describe('audio health results', () => {
  const report = {
    reason: 'none', tracks: 2, stereo_tracks: 1, warnings: ['right_silent', 'full_scale'],
    mean_dbfs: -12.98, peak_dbfs: 0, integrated_lufs: -13.1,
  }

  it('shows warnings, units and the scope of multi-track statistics', () => {
    const html = result(report)
    expect(html).toContain('Silent right channel')
    expect(html).toContain('Peak reached full scale')
    expect(html).toContain('Highest values across 2 tracks')
    expect(html).toContain('Mean -12.98 · Peak 0 dBFS')
    expect(html).toContain('-13.1 LUFS')
    expect(html).not.toContain('No one-sided silence')
  })

  it('does not present an unavailable measurement as a successful check', () => {
    expect(result(undefined)).toBe('-')
    expect(result(report, { status: 'cached' })).toBe('-')
    expect(result(report, { cached: true })).toBe('-')
    expect(result({ ...report, reason: 'incomplete' })).not.toContain('Silent right')
    expect(result({ reason: 'no_audio_track' })).toContain('No audio track')
    const html = result({ reason: 'none', stereo_tracks: 0, integrated_lufs: null })
    expect(html).toContain('Stereo check unavailable')
    expect(html).toContain('LUFS unavailable')
    expect(html).not.toContain('No one-sided silence')
    const quiet = result({ reason: 'none', warnings: ['quiet'], mean_dbfs: null, peak_dbfs: null })
    expect(quiet).toContain('Low mean level')
    expect(quiet).toContain('Mean −∞ · Peak −∞ dBFS')
  })
})
