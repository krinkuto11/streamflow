import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ChannelScoreExplanation, draftRequest, ScorePreview } from './ScorePreview.jsx'
import { ScoreReport } from './ScoreReport.jsx'

const profile = {
  stream_checking: { enabled: true, min_bitrate: 2000 }, scoring_weights: { bitrate: 0.2 },
  run_actions: { before: ['private'] }, description: 'private',
}
const sample = { bitrate_kbps: 7000, fps: 50, resolution: '1920x1080', video_codec: 'h264',
  audio_codec: 'aac', silent_audio_detected: false, silent_audio_probe_ran: true }
const trace = {
  weights: { bitrate: 0.5 }, contributions: { bitrate: 0.4, audio: 0.9 }, total: 1.3,
  bitrate_target: 8000, fps_target: 60, prefer_h265: true, playback_deduction: 0.02,
  startup_target: 3000, startup_deduction: 0.03, rounded: 1.25, loop_deduction: 0.1,
}
const row = { stream_id: 7, score: 1.15, notes: [], missing: [], thresholds: { min_bitrate_kbps: 2000,
  minimum_probe_completion_percent: 80 }, provider_mode: 'standard', trace, compared_to: 8, decided_by: 'previous_order' }
const before = { status: 'ok', order: [7, 8], rows: [row], weights: { use_playback_stability: true },
  mode: 'quality', profile_id: 41, priority: [] }
const run = { source: 'run', run_id: 3, name: 'Channel', channel_id: 4, before,
  streams: [{ stream_id: 7, name: 'Candidate', account_id: 2, sample }, { stream_id: 8, protected: true }] }

describe('score explanation and preview', () => {
  it('only submits the channel selection and relevant profile sections and binds edits to a new key', () => {
    const request = draftRequest('41', profile, [4, 5])
    expect(request.key).not.toContain('private')
    expect(JSON.parse(request.key)).toMatchObject({ channel_ids: [4, 5], profile_id: '41',
      draft: { stream_checking: { min_bitrate: 2000 }, scoring_weights: { bitrate: 0.2 } } })
    expect(draftRequest('41', profile, [5]).key).not.toBe(request.key)
    expect(draftRequest('41', { ...profile, scoring_weights: { bitrate: 0.3 } }, [4, 5]).key).not.toBe(request.key)
    expect(JSON.parse(draftRequest('new', profile, [4]).key)).not.toHaveProperty('profile_id')
    expect(renderToStaticMarkup(<ScorePreview profileId="41" profile={profile} />)).toContain('Preview scores')
    expect(renderToStaticMarkup(<ChannelScoreExplanation channelId={4} runId={3} />)).toContain('Explain this ranking')
  })

  it('renders the recorded inputs, actual contributions, penalties, protected assignments and ties', () => {
    const html = renderToStaticMarkup(<ScoreReport channel={run} />)
    for (const text of ['Run #3', 'Profile #41', 'Account #2', '7000 kbps', 'Exact tie', 'against #8',
      'Total 1.3', 'Playback stability', 'Startup beyond 3000 ms', 'Loop deduction', 'Final score 1.15',
      'Viewer protected', 'blank untested', 'Silence clear']) expect(html).toContain(text)
  })

  it('respects privacy for the channel and source names', () => {
    const stream = { ...run.streams[0], name: 'Source 192.0.2.41' }
    const html = renderToStaticMarkup(<ScoreReport channel={{ ...run, name: 'Channel 192.0.2.42', streams: [stream] }} />)
    expect(html).not.toContain('192.0.2.')
  })

  it('distinguishes saved rules and an incomplete draft, legacy outcomes and local data', () => {
    const after = { ...before, order: null, status: 'incomplete', rows: [{ ...row, score: null,
      decided_by: undefined, compared_to: undefined, missing: ['missing_blank'] }] }
    const html = renderToStaticMarkup(<ScoreReport channel={{ ...run, after }} preview saved />)
    for (const text of ['Saved #1', 'Draft unranked', 'missing blank', 'Insufficient evidence']) expect(html).toContain(text)
    const legacy = { source: 'legacy', channel_id: 4, streams: [] }
    expect(renderToStaticMarkup(<ScoreReport channel={legacy} />)).toContain('Only recorded outcomes')
    expect(renderToStaticMarkup(<ScoreReport preview channel={{ ...legacy, source: 'inventory', after }} />))
      .toContain('Current local inventory only')
  })
})
