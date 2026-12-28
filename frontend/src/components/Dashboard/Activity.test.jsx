import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { LiveCheckFacts, MaintenanceButtons, SystemSummary } from './Activity.jsx'
import { LiveBar } from './RunStatus.jsx'
import StreamFlowInitializingScreen from './StreamFlowInitializingScreen.jsx'
import { ResultButtons } from './QualityResults.jsx'
import { liveRun } from '@/lib/live-run.js'

describe('Dashboard activity', () => {
  it('uses the same counts, destination and remaining time on other pages', () => {
    const run = { state: 'running', stage: 'quality_checking' }
    const view = liveRun({ run_status: run }, { queue: { completed: 2, in_progress: 1, eta_seconds: 120 } }, Date.now())
    const banner = renderToStaticMarkup(<MemoryRouter><LiveBar view={view} /></MemoryRouter>)
    const facts = renderToStaticMarkup(<LiveCheckFacts view={view} run={run} />)
    expect(banner).toContain('2/3 channels')
    for (const html of [facts, banner]) expect(html).toContain(view.timing.remaining)
    expect(banner).toContain('href="/#active-check"')
    expect(renderToStaticMarkup(<LiveBar view={{ active: false }} />)).toBe('')
  })
  it('distinguishes startup recovery from a deliberate pause throughout the UI', () => {
    const run = { run_id: 'a', state: 'paused', can_discard: true, can_resume: true, can_pause: true,
      progress: { current: 12, total: 40 }, auto_resume_pending: true }
    const view = liveRun({ run_status: run }, {}, 0)
    const banner = renderToStaticMarkup(<MemoryRouter><LiveBar view={view} /></MemoryRouter>)
    expect(banner).toContain('Auto-resume pending')
    expect(banner).toContain('Waiting for Dispatcharr')
    expect(banner).toContain('12/40 channels')
    expect(banner).not.toContain('Full Check paused')
    const actions = renderToStaticMarkup(<MaintenanceButtons run={run} />)
    for (const action of ['Keep paused', 'Resume now', 'Discard paused run']) expect(actions).toContain(action)
    const startup = data => renderToStaticMarkup(<StreamFlowInitializingScreen run={data} onPause={() => {}} />)
    expect(startup(run)).toContain('Keep paused')
    expect(startup({ ...run, run_id: null })).not.toContain('Keep paused')
    const paused = { ...run, auto_resume_pending: false, can_pause: false }
    expect(startup(paused)).not.toContain('Keep paused')
    expect(liveRun({ run_status: paused }, {}, 0)).toMatchObject({
      label: 'Full Check paused', autoResumePending: false, timing: { remaining: 'Paused' },
    })
  })
  it('only offers actions belonging to a known run and explains a blocked resume', () => {
    const render = run => renderToStaticMarkup(<MaintenanceButtons run={run} />)
    expect(render({ can_pause: true })).toBe('')
    expect(render({ run_id: 'a', can_pause: true })).toContain('Pause')
    expect(render({ run_id: 'a', can_resume: true })).toContain('Resume')
    const run = { run_id: 'a', state: 'paused', can_discard: true, resume_blocked_reason: 'Profile changed' }
    expect(render(run)).toContain('Discard paused run')
    expect(render(run)).not.toContain('Resume')
    const html = renderToStaticMarkup(<LiveCheckFacts run={run} view={liveRun({ run_status: run }, {}, 0)} />)
    expect(html).toContain('Profile changed')
    expect(html).toContain('start a new Full Check')
  })
  it('distinguishes unverified checks and unavailable viewers from zero', () => {
    const html = renderToStaticMarkup(<ResultButtons result={{ total: 2,
      counts: { working: 2, failed: 0, quality: 0, freeze: 0, blank: 0, silence: 0, unchecked: 0 },
      unverified: { silence: 2, blank: 0, freeze: 1 } }} />)
    expect(html).toContain('Not verified')
    expect(html).toContain('Silence unverified 2')
    expect(html).toContain('Frozen picture unverified 1')
    expect(html).not.toContain('Black screen unverified')
    const overview = renderToStaticMarkup(<MemoryRouter><SystemSummary /></MemoryRouter>)
    expect(overview).toContain('Decoder unknown')
    expect(overview).not.toContain('0 clients')
  })
})
