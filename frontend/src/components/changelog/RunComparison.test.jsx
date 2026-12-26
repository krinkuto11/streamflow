import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'

import Changelog from '@/pages/Changelog.jsx'
import { activityQuery, compareQuery, comparisonParams, isComparison, pinnedComparisonChanges } from '@/lib/changelog-filters.js'
import { ComparisonResults } from './RunComparison.jsx'

describe('URL-backed changelog controls', () => {
  it('keeps the activity query unchanged while drilling into another page of the selected run', () => {
    const activity = new URLSearchParams('source=full_runs&action=automation_run&days=1&page=4')
    const detail = compareQuery(activity, { run_id: 35, category: 'unchecked_silence' })
    const page = compareQuery(detail, { result_page: 2 })
    expect(isComparison(activity)).toBe(false)
    expect(isComparison(page)).toBe(true)
    expect(comparisonParams(page)).toEqual({ run_id: '35', category: 'unchecked_silence', days: '1', page: '2' })
    const narrowed = compareQuery(page, { change: 'missing', channel_id: 42, provider_id: 7, profile_id: 8 })
    expect(comparisonParams(narrowed)).toMatchObject({
      run_id: '35', channel_id: '42', provider_id: '7', profile_id: '8', change: 'missing', page: '1',
    })
    expect(activityQuery(narrowed).toString()).toBe(activity.toString())
    expect(activityQuery(compareQuery(narrowed, { days: 7 })).toString()).toBe(activity.toString())
    expect(page.get('result_page')).toBe('2')
  })

  it('pins the displayed check on pagination but clears stale IDs on changes to dates or scope', () => {
    const start = new URLSearchParams('compare=1')
    const pin = values => compareQuery(start, pinnedComparisonChanges({}, { id: 45 }, values))
    expect(comparisonParams(pin({ result_page: 2 }))).toMatchObject({ run_id: '45', page: '2' })
    const earlier = pin({ baseline_id: 41 })
    expect(comparisonParams(earlier)).toMatchObject({ run_id: '45', baseline_id: '41' })
    expect(comparisonParams(compareQuery(earlier, { from: '2026-01-30' })))
      .toEqual({ days: '7', page: '1', from: '2026-01-30' })
    const range = pin({ scope: 'range' })
    expect(comparisonParams(range)).toEqual({ days: '7', page: '1', scope: 'range' })
    expect(comparisonParams(compareQuery(range, { run_id: 48 }))).toEqual({ days: '7', page: '1', run_id: '48' })
  })

  it('opens the comparison controls directly from a dashboard link and renders no stale results', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/changelog?run_id=123&category=failed']}>
        <Changelog />
      </MemoryRouter>
    )
    for (const text of ['Check results', 'Provider', 'Channel', 'Profile', 'Compare with', 'Result or issue',
      'Run ID', 'value="123"', 'Loading saved checks', 'Activity history']) expect(html).toContain(text)
    expect(html).toContain('value="failed" selected=""')
    expect(html).not.toContain('matching assignments')
  })
})

const run = { id: 51, type: 'automation_run', timestamp: '2026-12-24T11:00:00Z' }
const assignment = {
  run_id: run.id, stream_id: 21, stream: 'Source one', channel_id: 7, channel: 'News',
  provider: 'Test', provider_id: 42, profile: 'Morning', profile_id: 5,
  measured: true, rank: 1, rank_source: 'selection', reason: 'blank_detected',
  outcomes: ['blank', 'quality'], unverified: ['silence'],
}
const item = {
  current: assignment, previous: { ...assignment, run_id: 49, outcomes: ['working'], rank: 2, reason: null },
  channel_id: 7, stream_id: 21, run_id: 51, baseline_id: 49, change: 'new',
  last_working_lost: true, top_changed: true, previous_top_id: 16,
}
const data = {
  items: [item], counts: { new: 1, top_changed: 1, last_working_lost: 1 },
  run_count: 1, matches: 1, page: 1, page_size: 50, run, baseline: { ...run, id: 49 },
}

describe('comparison evidence', () => {
  it('shows both recorded orders, stable IDs, overlapping detectors and one clickable row per change', () => {
    const html = renderToStaticMarkup(<ComparisonResults data={data} query={{ category: 'blank', change: 'new' }} />)
    for (const label of ['Earlier #49', 'Current #51', 'Selected #2', 'Selected #1', 'Last working source lost',
      'Top source #16 → #21', '1 matching assignment', 'Silence', 'Black screen', 'Quality issues', 'Source one',
      'News', 'Test', 'Morning', 'aria-haspopup="dialog"', 'aria-pressed="true"']) expect(html).toContain(label)
  })

  it('keeps previous-only assignments and missing baselines visibly separate', () => {
    const beforeOnly = { ...data, items: [{ ...item, current: null, change: 'missing' }] }
    const html = renderToStaticMarkup(<ComparisonResults data={beforeOnly} query={{ scope: 'range' }} />)
    expect(html).toContain('Current #51 · No recorded assignment')
    expect(html).toContain('Open check #51')
    const empty = renderToStaticMarkup(<ComparisonResults data={{ ...data, baseline: null, items: [], matches: 0 }} query={{}} />)
    expect(empty).toContain('No comparable baseline')
    expect(empty).toContain('No assignments match')
  })
})
