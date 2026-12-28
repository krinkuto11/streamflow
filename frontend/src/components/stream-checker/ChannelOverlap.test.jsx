import { renderToStaticMarkup as render } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Dashboard from '@/pages/Dashboard.jsx'
import { useRunStatus } from '@/components/Dashboard/RunStatus.jsx'
import { liveRun, readRunStatus } from '@/lib/live-run.js'
import { getCurrentProgressDisplay } from '@/lib/stream-checker-progress-display.js'
import { getOperatorHelpDetailTopic } from '@/lib/operator-help-content.js'
import { settingsLocation } from '@/lib/settings-navigation.js'
import { RunPolicy } from '@/components/Automation/SettingsFields.jsx'
import { LiveCheckFacts } from '@/components/Dashboard/Activity.jsx'
import { CurrentProgress } from './CurrentProgress.jsx'

vi.mock('@/components/Dashboard/RunStatus.jsx', () => ({ useRunStatus: vi.fn() }))

const run = { state: 'running', stage: 'quality_checking', progress: { current: 12, total: 25 } }
const first = {
  channel_id: 8, channel_name: 'News', phase: 'measuring',
  total: 11, running: 3, waiting: 1, pending: 2, finished: 4, skipped: 1,
  wait_reasons: ['provider_capacity'],
  accounts: [{ account_id: 12, name: 'West', running: 1 }, { account_id: 13, name: 'East', running: 2 }],
}
const second = {
  channel_id: 9, channel_name: 'Sports', phase: 'measuring',
  total: 5, running: 1, waiting: 0, pending: 4, finished: 0, skipped: 0,
  wait_reasons: [], accounts: [{ account_id: 14, name: 'West', running: 1 }],
}
const queue = {
  channel_overlap_enabled: true, active_channels: [first, second], in_progress: 2,
  completed: 2, queue_size: 11, processed_streams_count: 21, total_streams_count: 230,
}
const progress = {
  channel_id: 8, channel_name: 'News', step: 'Measuring', percentage: 30,
  streams_detail: [{ id: 21, name: 'News feed', status: 'checking' }],
}

function snapshot({ check = run, channels = queue.active_channels, changes, status, stale } = {}) {
  const checker = { queue: { ...queue, active_channels: channels, ...changes }, progress, ...status }
  const view = liveRun({ run_status: check }, checker, 0, stale)
  const display = getCurrentProgressDisplay(checker, checker.progress)
  return {
    view,
    dashboard: render(<LiveCheckFacts view={view} run={check} />),
    current: compact => render(<CurrentProgress display={display} status={checker}
      view={view} progress={checker.progress} compact={compact} />),
  }
}

describe('Full Check channel overlap', () => {
  const event = {
    sync_batch_execution_active: true, stream_checking_mode: true,
    progress: { ...progress, channel_id: 17, channel_name: 'Cup 203.0.113.8',
      is_single_channel_check: true, run_mode: 'teamarr_preflight', percentage: 6,
      streams_detail: [{ id: 33, name: 'Event feed', status: 'checking' }] },
  }
  const boundary = { channel_overlap_limit: 4, current_channel: 17, in_progress: 0,
    channel_overlap_primary_id: null, completed: 12, queue_size: 13 }

  it('keeps the window and Full Check counters while showing a priority preflight separately', () => {
    const { view, dashboard, current } = snapshot({ changes: boundary, channels: [], status: event })
    expect(view).toMatchObject({ label: 'Full Check · Teamarr Preflight', channels: '12/25 channels',
      percent: 48, steadyOverlap: true, overlapPrimary: null })
    for (const html of [dashboard, current(true), current(false)]) {
      expect(html).toContain('Fourth channel')
      expect(html).toContain('Teamarr Preflight · Cup [hidden endpoint] (#17)')
      expect(html).not.toContain('203.0.113.8')
      expect(html).toContain('Waiting for event checks')
      expect(html).not.toContain('Primary channel details')
    }
    expect(current(false)).toContain('Event feed')
    // Previous primary data cannot bleed into a priority check, or vice versa.
    const next = snapshot({ changes: { ...boundary, channel_overlap_primary_id: 8 } })
    expect(next.current(false)).toContain('Primary channel details · News (#8)')
    expect(next.current(false)).not.toContain('Event feed')
    expect(snapshot({ changes: { ...boundary, channel_overlap_primary_id: 8 }, status: event }).dashboard)
      .not.toContain('News')
  })

  it('requires a current inline preflight and respects disabled overlap', () => {
    for (const options of [
      { stale: true }, { check: { ...run, state: 'paused' } }, { check: { state: 'completed' } },
      { check: { ...run, state: 'queued' } }, { changes: { ...boundary, current_channel: 18 } },
      { status: { ...event, progress_stale: true } }, { status: { ...event, parallel_checks: [{}] } },
      { status: { ...event, sync_batch_execution_active: false } },
      { status: { ...event, progress: { ...event.progress, run_mode: 'single_channel_check' } } },
    ]) {
      const { view } = snapshot({ changes: boundary, status: event, ...options })
      expect(view.preflight).toBeNull()
      expect(view.steadyOverlap).toBe(false)
    }
    const standalone = snapshot({ check: {}, changes: boundary, status: event })
    expect(standalone.view.label).toBe('Single channel check')
    const sequential = snapshot({ status: event, changes: { ...boundary, channel_overlap_enabled: false, channel_overlap_limit: 1 } })
    expect(sequential.view.channels).toBe('12/25 channels')
    expect(sequential.current(false)).toContain('Event feed')
    expect(sequential.current(false)).not.toContain('Fourth channel')
  })

  it('replaces the single-channel dashboard label and masks it when the pair clears', () => {
    function page(channels) {
      const status = { run_status: run }
      const streamCheckerStatus = { checking: true, queue: { ...queue, active_channels: channels },
        progress: { ...progress, channel_name: 'News 203.0.113.8' } }
      useRunStatus.mockReturnValue({ status, streamCheckerStatus, now: 0, view: liveRun(status, streamCheckerStatus, 0) })
      return render(<MemoryRouter><Dashboard /></MemoryRouter>)
    }
    const pair = page([first, second])
    expect(pair).toContain('Both channels measuring')
    expect(pair).not.toContain('Checking now')
    const single = page([])
    expect(single).toContain('Checking now')
    expect(single).toContain('News [hidden endpoint]')
    expect(single).not.toContain('203.0.113.8')
  })

  it('shows the same ordered pair in both views without changing cumulative or batch counts', () => {
    const { view, dashboard, current } = snapshot()
    expect(view.channels).toBe('12/25 channels')
    expect(view.streams).toContain('Current batch · 21/230 streams processed')
    for (const html of [dashboard, current(false), current(true)]) {
      expect(html).toContain('Both channels measuring')
      expect(html).toContain('aria-label="Channel overlap"')
      const [a, b] = html.split('<article aria-labelledby=').slice(1).map(block => block.split('</article>')[0])
      expect(a).toContain('News (#8)')
      expect(a).toContain('West (#12)')
      expect(a).toContain('East (#13)')
      expect(a).toContain('2 running')
      expect(a).not.toContain('West (#14)')
      expect(a).toContain('Waiting for a provider slot')
      expect(b).toContain('Sports (#9)')
      expect(b).toContain('West (#14)')
      expect(b).not.toContain('East (#13)')
      expect(b).not.toContain('Waiting for a provider slot')
      for (const [label, n] of Object.entries({ Running: 3, Waiting: 1, Pending: 2, Finished: 4, Skipped: 1, Total: 11 })) {
        expect(a).toMatch(new RegExp(label + '</dt><dd[^>]*>' + n + '</dd>'))
      }
    }
    for (const html of [current(false), current(true)]) {
      expect(html).toContain('Primary channel details · News (#8)')
      expect(html).toContain('aria-label="Primary channel progress"')
      expect(html).toContain('News feed')
      expect(html.indexOf('Sports (#9)')).toBeLessThan(html.indexOf('Primary channel details'))
    }
    expect(current(false)).toContain('aria-label="Stream Progress Tracking"')
    expect(current(true)).not.toContain('<table')
  })

  it('distinguishes a pair waiting on capacity from simultaneous running probes', () => {
    const waiting = { ...second, running: 0, waiting: 1, wait_reasons: ['viewers', 'global_limit'], accounts: [] }
    const { dashboard } = snapshot({ channels: [first, waiting] })
    expect(dashboard).toContain('One channel measuring')
    expect(dashboard).not.toContain('Both channels measuring')
    expect(dashboard).toContain('Waiting for capacity')
    expect(dashboard).toContain('Viewer playback is using capacity')
    expect(dashboard).toContain('Global worker limit reached')
    expect(dashboard).not.toContain('West (#14)')
    const done = { ...first, running: 0, pending: 0, waiting: 0, finished: 10, phase: 'waiting_for_pair' }
    const idle = snapshot({ channels: [done, waiting] }).dashboard
    expect(idle).toContain('No probes running')
    expect(idle).toContain('Waiting for paired channel')
    expect(idle).not.toContain('Running by account')
  })

  it.each([3, 4])('keeps roles, counters, masked accounts and one primary grid for %i channels', limit => {
    const channels = [first, second,
      { ...second, channel_id: 10, channel_name: 'News 203.0.113.1', accounts: [{ account_id: 88, name: 'West 203.0.113.2', running: 1 }] },
      { ...second, channel_id: 11, channel_name: 'Films', accounts: [{ account_id: 9, name: 'West', running: 1 }] },
    ].slice(0, limit)
    const { dashboard, current } = snapshot({ channels, changes: { in_progress: limit, channel_overlap_limit: limit } })
    for (const html of [dashboard, current(false), current(true)]) {
      expect(html).toContain(limit + ' of ' + limit + ' channels measuring')
      expect(html).toContain('Up to ' + limit + ' channels')
      const panel = html.split('aria-label="Channel overlap"')[1].split('</section>')[0]
      const cards = panel.split('<article aria-labelledby=').slice(1).map(block => block.split('</article>')[0])
      expect(cards).toHaveLength(limit)
      expect(cards[0]).toContain('Primary channel')
      expect(cards[1]).toContain('Second channel')
      expect(cards[2]).toContain('Third channel')
      expect(cards[2]).toContain('News [hidden endpoint] (#10)')
      expect(cards[2]).toContain('West [hidden endpoint] (#88)')
      expect(html).not.toContain('203.0.113.')
      if (limit === 4) {
        expect(cards[3]).toContain('Fourth channel')
        expect(cards[3]).toContain('Films (#11)')
        expect(cards[3]).toContain('West (#9)')
      }
    }
    expect(current(true).match(/Primary channel details/g)).toHaveLength(1)
  })

  it('distinguishes the effective maximum, admitted channels and active probes', () => {
    const changes = { channel_overlap_limit: 4 }
    const waiting = { ...second, channel_id: 10, running: 0, waiting: 1, accounts: [], wait_reasons: ['viewers'] }
    const mixed = snapshot({ channels: [first, second, waiting], changes })
    expect(mixed.dashboard).toContain('Up to 4 channels')
    expect(mixed.dashboard).toContain('2 of 3 channels measuring')
    expect(mixed.current(true)).toContain('Waiting for capacity')
    expect(snapshot({ channels: [], changes }).dashboard).toContain('Updating channels')
    expect(snapshot({ changes }).dashboard).toContain('Both channels measuring')
    expect(snapshot({ channels: [first, second, first], changes }).view.overlapChannels).toBeNull()
    expect(snapshot({ channels: [first, second, waiting], changes: { channel_overlap_limit: 2 } }).view.overlapChannels).toBeNull()
    for (const channel_overlap_limit of [1, 0, 5, 2.5]) {
      expect(snapshot({ changes: { channel_overlap_limit } }).dashboard).not.toContain('Channel overlap')
    }
  })

  it.each([
    ['rechecking', 'Rechecking'], ['loop_testing', 'Testing for loops'], ['saving', 'Saving results'],
    ['queued', 'Queued'], ['awaiting_validation', 'Awaiting validation'],
  ])('labels the %s stage independently of the active count', (phase, label) => {
    const { dashboard } = snapshot({ channels: [{ ...first, phase },
      { ...second, phase: 'awaiting_validation', finished: 5, running: 0, pending: 0, accounts: [] }] })
    expect(dashboard).toContain(label)
    expect(dashboard).not.toContain('Both channels measuring')
  })

  it.each([2, 3, 4])('keeps %i positions from handoff through the last channel', limit => {
    const changes = { channel_overlap_limit: limit, channel_overlap_primary_id: 9, in_progress: 1 }
    const last = snapshot({ channels: [second], changes })
    const between = snapshot({ channels: [], changes: { ...changes, channel_overlap_primary_id: null } })
    const next = snapshot({ channels: [], changes, status: { progress: null } })
    const updated = snapshot({ channels: [], changes, status: { progress: {
      ...progress, channel_id: 9, channel_name: 'Sports', streams_detail: [],
    } } })
    for (const step of [last, between, next, updated]) {
      for (const html of [step.dashboard, step.current(false), step.current(true)]) {
        const panel = html.split('aria-label="Channel overlap"')[1].split('</section>')[0]
        const articles = panel.match(/<article /g) || []
        const placeholders = panel.match(/data-overlap-placeholder/g) || []
        expect(articles.length + placeholders.length).toBe(limit)
        expect(html).not.toContain('News feed')
        expect(html).not.toContain('News (#8)')
        expect(html).not.toContain('Current channel progress')
        expect(html).not.toContain('No wait reason reported')
        if (limit === 4) expect(panel).toContain('2xl:grid-cols-4')
        if (limit === 3) expect(panel).toContain('xl:grid-cols-3')
      }
    }
    expect(last.current(false)).toContain('One channel measuring')
    expect(last.dashboard).toContain('Sports (#9)')
    expect(between.current(true)).toContain('Updating channels')
    expect(between.current(true)).not.toContain('Running by account')
    expect(next.current(true)).toContain('Waiting for primary channel details.')
    expect(updated.current(false)).toContain('Primary channel progress')
    expect(updated.dashboard).toContain('Primary channel only')
    expect(updated.current(false)).toContain('Sports (#9)')
  })

  it('drops contradictory handoff rows and hides the old primary until its replacement arrives', () => {
    const changes = { channel_overlap_limit: 4, channel_overlap_primary_id: 10 }
    const mixed = snapshot({ channels: [first, second], changes })
    for (const html of [mixed.dashboard, mixed.current(false)]) {
      expect(html).toContain('Updating channels')
      expect(html).not.toContain('Sports (#9)')
      expect(html).not.toContain('News feed')
      expect(html).not.toContain('Running by account')
    }
    const ended = snapshot({ channels: [], changes, check: { state: 'completed' } })
    expect(ended.current(false)).not.toContain('data-overlap-placeholder')
    expect(ended.dashboard).not.toContain('Updating channels')
  })

  it('keeps the configured width when three measurements become two or one', () => {
    const changes = { channel_overlap_limit: 4, channel_overlap_primary_id: first.channel_id }
    for (const channels of [[first, second, { ...second, channel_id: 12 }], [first, second], [first]]) {
      const current = snapshot({ channels, changes }).current(false)
      expect(current).toContain('2xl:grid-cols-4')
      expect(current.match(/data-overlap-placeholder/g)).toHaveLength(4 - channels.length)
      expect(current.match(/Primary channel details/g)).toHaveLength(1)
      expect(current).toContain('News feed')
    }
  })

  it('distinguishes enabled single-channel operation from legacy and invalid responses', () => {
    const { dashboard, current } = snapshot({ channels: [] })
    for (const html of [dashboard, current(true)]) {
      expect(html).toContain('Channel overlap enabled · No active pair')
      expect(html).not.toContain('aria-label="Channel overlap"')
    }
    expect(current(false)).toContain('News feed')
    expect(current(false)).not.toContain('Primary channel details')
    for (const active_channels of [undefined, null, [first], [first, first], [{ ...first, total: 0 }, second]]) {
      const legacy = snapshot({ changes: { active_channels } })
      expect(legacy.dashboard).not.toContain('Channel overlap')
      expect(legacy.current(false)).not.toContain('Channel overlap')
      expect(legacy.current(false)).toContain('News feed')
    }
  })

  it('never promotes stale, paused, unrelated or disabled checks to an active pair', () => {
    for (const options of [
      { stale: true }, { status: { progress_stale: true } }, { status: { progress: { ...progress, stale: true } } },
      { check: { ...run, state: 'paused' } }, { check: { state: 'completed' } },
      { check: { ...run, stage: 'stream_matching' } }, { changes: { channel_overlap_enabled: false } },
      { status: { single_channel_check_active: true } }, { status: { parallel_checks: [{}] } },
    ]) {
      const { dashboard, current } = snapshot(options)
      for (const html of [dashboard, current(true)]) {
        expect(html).not.toContain('Channel overlap')
        expect(html).not.toContain('Sports (#9)')
      }
    }
  })

  it('waits for the matching primary grid even if the pair arrives before progress', () => {
    for (const stale of [null, { ...progress, channel_id: second.channel_id }]) {
      const html = snapshot({ status: { progress: stale } }).current(false)
      expect(html).toContain('Both channels measuring')
      expect(html).toContain('Waiting for primary channel details.')
      expect(html).not.toContain('News feed')
      expect(html).not.toContain('Stream Progress Tracking')
    }
  })

  it('masks addresses in text and labels and never guesses missing account assignments', () => {
    const url = 'https://user:token@203.0.113.8/secret'
    const hidden = { ...first, channel_name: 'News ' + url, wait_reasons: [url],
      accounts: [{ account_id: 7, name: 'West 203.0.113.9', running: 2 }, { account_id: null, name: null, running: 1 }] }
    const { dashboard, current } = snapshot({ channels: [hidden, { ...second, accounts: [] }] })
    for (const html of [dashboard, current(true)]) {
      expect(html).toContain('News [hidden endpoint] (#8)')
      expect(html).toContain('West [hidden endpoint] (#7)')
      expect(html).toContain('Unknown account')
      expect(html).toContain('Account breakdown unavailable')
      expect(html).not.toContain('user:token')
      expect(html).not.toContain('203.0.113.')
    }
  })

  it('uses the existing embedded progress poll once for the pair', async () => {
    const checker = { getStatus: vi.fn().mockResolvedValue({ data: { queue, progress } }), getProgress: vi.fn() }
    const automation = { getStatus: vi.fn().mockResolvedValue({ data: { run_status: run } }) }
    const { status, streamCheckerStatus } = await readRunStatus(automation, checker, new AbortController().signal)
    expect(liveRun(status, streamCheckerStatus, 0).overlapChannels).toHaveLength(2)
    expect(checker.getStatus).toHaveBeenCalledTimes(1)
    expect(automation.getStatus).toHaveBeenCalledTimes(1)
    expect(checker.getProgress).not.toHaveBeenCalled()
  })

  it('links help to the advanced run policy and explains both live views', () => {
    const entry = getOperatorHelpDetailTopic('stream-checker').settings.find(item => item.name === 'Channel overlap (experimental)')
    expect(settingsLocation(entry.locationTo.slice(9))).toMatchObject({ tab: 'run-policy', target: 'allow-channel-overlap' })
    const html = render(<RunPolicy data={{ allow_channel_overlap: true }} />)
    expect(html).toContain('id="allow-channel-overlap"')
    expect(html).toContain('aria-describedby="channel-overlap-hint"')
    expect(html).toContain('value="2" selected=""')
    expect(render(<RunPolicy data={{ allow_channel_overlap: false, channel_overlap_limit: 4 }} />)).toContain('value="1" selected=""')
    for (const channel_overlap_limit of [2, 3, 4]) {
      const data = { allow_channel_overlap: true, channel_overlap_limit }
      expect(render(<RunPolicy data={data} />)).toContain('value="' + channel_overlap_limit + '" selected=""')
      expect(render(<RunPolicy basic data={data} />)).toContain('up to ' + channel_overlap_limit + ' channels')
    }
    expect(html).toContain('Dashboard and Stream Checker')
    expect(render(<RunPolicy basic data={{ allow_channel_overlap: true }} />)).not.toContain('id="allow-channel-overlap"')
  })
})
