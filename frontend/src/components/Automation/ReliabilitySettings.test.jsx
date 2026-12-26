import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ReliabilitySettings, reliabilityError, withReliabilitySetting } from './ReliabilitySettings.jsx'
import { draftRequest } from './ScorePreview.jsx'
import { ScoreReport } from './ScoreReport.jsx'

const profile = {
  id: 2, name: 'Standard',
  stream_checking: { enabled: true, min_bitrate: 4000, adaptive_intervals: { enabled: true } },
  scoring_weights: { bitrate: 0.3 },
}

describe('Reliability scoring', () => {
  it('starts off and keeps advanced fields when the profile switch changes', () => {
    const html = renderToStaticMarkup(<ReliabilitySettings profile={profile} onChange={() => {}} />)
    expect(html).toContain('aria-checked="false"')
    expect(html).toContain('600 seconds and 60 playback samples')
    const modified = withReliabilitySetting(profile, 'reliability_weight', 0.18)
    const enabled = withReliabilitySetting(modified, 'reliability_enabled', true)
    const disabled = withReliabilitySetting(enabled, 'reliability_enabled', false)
    expect(disabled).toMatchObject(profile)
    expect(disabled.stream_checking.reliability_weight).toBe(0.18)
    expect(profile.stream_checking).not.toHaveProperty('reliability_enabled')
    expect(reliabilityError(disabled.stream_checking)).toBeNull()
  })

  it('compares only this rule without enabling or overwriting the draft', () => {
    const ordinary = JSON.parse(draftRequest('2', profile, [44]).key)
    const compare = JSON.parse(draftRequest('2', profile, [44], true).key)
    expect(compare).toEqual({ ...ordinary, reliability_preview: true })
    expect(compare.draft.stream_checking).not.toHaveProperty('reliability_enabled')
    const invalid = withReliabilitySetting(profile, 'reliability_min_checks', '')
    expect(draftRequest('2', invalid, [44], true).error).toContain('5 to 30')
    expect(reliabilityError({ reliability_enabled: false, reliability_weight: 1 })).toContain('0 to 25%')
    expect(reliabilityError({ reliability_min_checks: 5.2 })).toBeTruthy()
    expect(reliabilityError({ reliability_min_checks: 30, reliability_weight: 0.25 })).toBeNull()
  })

  it('explains sample coverage, excluded observations and score deductions', () => {
    const reliability = { state: 'eligible', checks: 6, issues: 2, minimum: 5, weight: 0.1,
      events: 3, outages: 1, unchecked: 2, reports: 64, capped: true,
      playback_used: true, playback_samples: 91, playback_seconds: 900, playback_score: 0.8, deduction: 0.02 }
    const row = { stream_id: 7, score: 0.7, trace: {}, thresholds: {}, missing: [], notes: [], reliability }
    const result = { status: 'ok', order: [7], rows: [row] }
    const channel = { source: 'run', run_id: 1, channel_id: 44, streams: [{ stream_id: 7 }],
      reliability_preview: true, before: { ...result, rows: [] }, after: result }
    const html = renderToStaticMarkup(<ScoreReport channel={channel} preview />)
    for (const text of ['Reliability off', 'Reliability on', '2 defects in 6 checks', '64 reports (limit reached)',
      '91 samples in 900 s', '3 possible event placeholders', '1 possible outages', '2 unmeasured', '−0.02']) {
      expect(html).toContain(text)
    }
    const insufficient = renderToStaticMarkup(<ScoreReport preview channel={{ ...channel, after: {
      ...result, rows: [{ ...row, reliability: { ...reliability, state: 'insufficient', playback_used: false } }],
    } }} />)
    expect(insufficient).toContain('Too few measured checks')
    expect(insufficient).toContain('Requires 600 s and 60 samples')
  })
})
