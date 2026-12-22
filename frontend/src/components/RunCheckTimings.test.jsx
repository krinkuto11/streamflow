import { expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { RunCheckTimings } from './RunCheckTimings.jsx'

it('leaves old reports unchanged', () => {
  expect(renderToStaticMarkup(<RunCheckTimings />)).toBe('')
})

it('separates queue, admission, interrupted probes and analysis without partial totals', () => {
  const phase = { count: 10, median: 1.24, p95: 2, max: 8 }
  const timings = {
    phases: { queue_s: phase, wait_s: phase, preempted_s: phase, analysis_s: phase },
    counts: { measured: 8, skipped: 2, channels: 2, planned_streams_count: 10,
      planned_streams_count_channels: 2, retained_streams_count: 3, retained_streams_count_channels: 1 },
    wait_reasons_s: { active_viewers: 3, checking_capacity: 2, global_worker_limit: 4 },
    wait_by_account: { 25: phase }, longest_waits: [{ channel_id: 17, seconds: 8 }],
  }
  const html = renderToStaticMarkup(<RunCheckTimings timings={timings} />)
  for (const label of ['Queued before worker start', 'P95 wait 2.00 s', 'Active viewers',
    'Interrupted analysis', 'Analysis and recheck', 'Global worker limit', '8 measured',
    '2 skipped', 'Planned 10', 'Provider #25 wait', '#17 (8.00 s)']) expect(html).toContain(label)
  expect(html).not.toContain('Retained 3')
})
