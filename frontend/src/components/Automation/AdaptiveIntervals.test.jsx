import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { AdaptiveIntervals, intervalError, withAdaptiveIntervals } from './AdaptiveIntervals.jsx'
import { StepContent } from '@/pages/Changelog.jsx'

const profile = {
  id: 8,
  actions: { before: ['test'] },
  stream_checking: { grace_period: true, check_all_streams: true, remove_dead_streams: false },
}
const render = (value, onChange = vi.fn()) => renderToStaticMarkup(<AdaptiveIntervals profile={value} onChange={onChange} />)
const active = withAdaptiveIntervals(profile, { enabled: true })

describe('adaptive scheduling', () => {
  it('does not opt existing profiles in or write editor suggestions on opening', () => {
    const onChange = vi.fn()
    expect(render(profile, onChange)).toContain('aria-checked="false"')
    expect(onChange).not.toHaveBeenCalled()
    expect(profile.stream_checking).not.toHaveProperty('adaptive_intervals')
    expect(active.stream_checking.adaptive_intervals).toEqual({ enabled: true, stable_hours: 12, full_hours: 24 })
  })

  it('preserves profile fields and retains custom hours across toggles', () => {
    const changed = withAdaptiveIntervals(active, { stable_hours: 6, full_hours: 48 })
    const inactive = withAdaptiveIntervals(changed, { enabled: false })
    expect(inactive).toMatchObject(profile)
    expect(inactive.stream_checking.adaptive_intervals).toEqual({ enabled: false, stable_hours: 6, full_hours: 48 })
    expect(active.stream_checking.adaptive_intervals.stable_hours).toBe(12)
    const html = render(changed)
    for (const text of ['value="6"', 'value="48"', '2h Grace Period', 'manual Full Check', 'two healthy measurements']) {
      expect(html).toContain(text)
    }
  })

  it('explains why the switch is inactive for targeted profiles', () => {
    const html = render({ stream_checking: { check_all_streams: false } })
    expect(html).toContain('disabled=""')
    expect(html).toContain('Turn on Check All Streams in Channel')
  })

  it('keeps invalid input editable even if the user switches the feature off', () => {
    const html = render(withAdaptiveIntervals(active, { enabled: false, stable_hours: 25 }))
    expect(html).toContain('role="alert"')
    expect(html).toContain('at least as long')
    expect(html).toContain('aria-invalid="true"')
  })

  it.each([[3, 6, true], [72, 168, true], [6, 6, true], ['', 8, false], [3.5, 6, false],
    [2, 8, false], [73, 100, false], [5, 5, false], [6, 169, false], [24, 23, false]])(
    'checks stable/full limits %s/%s', (stable_hours, full_hours, valid) => {
      expect(intervalError({ stable_hours, full_hours }) === null).toBe(valid)
    }
  )

  it('distinguishes scheduled reuse from ordinary grace in the changelog', () => {
    const details = {
      skipped_streams_count: 1,
      skipped_streams: [{ id: 7, name: 'Backup', skip_reason: 'adaptive_interval' }],
      checked_streams: [{ stream_id: 7, stream_name: 'Backup', from_cache: true }],
    }
    const html = renderToStaticMarkup(<StepContent step={{ step: 'Quality Check', status: 'success', details }} />)
    expect(html).toContain('Stable source · adaptive interval')
    expect(html).toContain('Cached')
    expect(html).not.toContain('Grace period')
  })
})
