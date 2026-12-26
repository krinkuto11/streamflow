import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '@/services/api.js'
import { Button } from '@/components/ui/button.jsx'
import { ActionList } from './ActionList.jsx'
import { actionTypes, phases, sharedWarnings } from './run-action-steps.js'

export { runActionStatus, validateRunActions } from './run-action-steps.js'

const modes = {
  disabled: 'Disabled · An enabled step blocks its Full Check until the operator configures actions. Keep the lists empty or disable the steps.',
  simulation: 'Simulation · Steps are recorded without sending webhooks or controlling containers.',
  live: 'Live · Enabled actions can affect services during Full Checks.',
}
const outcomes = {
  succeeded: 'Succeeded', pending: 'Pending', simulated: 'Simulated', failed: 'Failed',
  skipped: 'Skipped', deferred: 'Deferred before sending', unknown: 'Delivery uncertain', planned: 'Planned',
}

export function ActionHistory({ history, profiles }) {
  const [limit, setLimit] = useState(30)
  const names = new Map(profiles.map(item => [String(item.id), item.name]))
  return <details className="min-w-0 rounded-lg border p-3">
    <summary className="cursor-pointer font-medium">Recent actions across profiles</summary>
    {!history.length && <p className="mt-2 text-sm text-muted-foreground">No recorded actions.</p>}
    <ol className="mt-2 max-h-80 divide-y overflow-auto text-sm">
      {history.slice(0, limit).map((event, index) => {
        const timestamp = new Date(event.at)
        const participants = (event.profiles || []).map(id => (names.get(String(id)) || 'Profile') + ' (#' + id + ')')
        return <li key={index} className="space-y-1 py-3 wrap-anywhere">
          <div className="flex flex-wrap justify-between gap-2 font-medium">
            <span>{phases[event.phase]} · {actionTypes[event.kind]?.label || 'Action'}</span>
            <span className={['failed', 'unknown'].includes(event.state) ? 'text-destructive' : ''}>
              {outcomes[event.state] || 'Unknown status'}
            </span>
          </div>
          {participants.length > 0 && <p>{participants.join(', ')}</p>}
          <p className="text-xs text-muted-foreground">
            {Number.isFinite(timestamp.getTime()) && <time dateTime={event.at}>{timestamp.toLocaleString()} · </time>}
            Run {event.run_id} · Action {event.id}
          </p>
          {event.reason && <p>{event.reason}</p>}
          {event.state === 'unknown' && <p>Verify the result at the destination before trying again.</p>}
        </li>
      })}
    </ol>
    {history.length > limit && <Button variant="outline" type="button" className="mt-2"
      onClick={() => setLimit(n => n + 30)}>Show more actions</Button>}
  </details>
}

export function RunActionEditor({ value, onChange, profileId, data }) {
  const { catalog, profiles = [], history = [] } = data || {}
  const actions = { before: value?.before || [], after: value?.after || [] }
  const warnings = sharedWarnings(actions, profiles, profileId)
  return <>
    {catalog && <p className="rounded-md border bg-muted/40 p-3 text-sm font-medium" role="status">
      {modes[catalog.mode] || 'Action mode unknown. Verify the operator settings.'}
    </p>}
    <details className="text-sm">
      <summary className="cursor-pointer font-medium">Setup, safety and shared steps</summary>
      <div className="mt-2 space-y-2 text-muted-foreground">
        <p>Profiles start with empty lists. An operator can supply <code className="wrap-anywhere">/app/data/run-actions.json</code> in
          the data volume. Keep destinations and secrets in this private file. Only approved aliases appear here.
          Omitting the mode selects simulation. Set live mode explicitly after testing.</p>
        <p>Only Full Checks with participating profiles use these actions. Queue work and single checks skip both lists.
          Choose manual or scheduled triggers per step. Optional failures are recorded. Use required steps for prerequisites.</p>
        <p>Docker steps need a separate helper. Webhooks work without the helper. Before using live restarts or webhooks,
          disable duplicate external restarts and set <code className="wrap-anywhere">external_restarts_disabled</code> to true
          in the private settings file. A successful response confirms acceptance. Add a health or connection
          check if the next step requires a ready service. Protect active playback before disruptive actions.</p>
        <p>Shared IDs run once per phase. Restarts for the same container also combine. Give independent webhooks
          different IDs. Align the order and settings for shared actions before running profiles together.</p>
      </div>
    </details>
    <p className="text-sm text-muted-foreground">
      Drag by the handle or use the arrow buttons to reorder steps. Save the profile to apply changes.
    </p>
    {!!warnings.length && <div role="alert" className="rounded-lg border border-amber-500/60 p-3 text-sm">
      <strong>These combinations may block a Full Check</strong>
      <ul className="mt-1 max-h-40 list-disc overflow-auto pl-4">
        {warnings.map(text => <li className="wrap-anywhere" key={text}>{text}</li>)}
      </ul>
      <p>The runner checks the actual set of participating profiles before starting.</p>
    </div>}
    {Object.keys(phases).map(phase => <ActionList key={phase} phase={phase} list={actions[phase]}
      profiles={profiles} profileId={profileId} catalog={catalog}
      onChange={steps => onChange({ ...actions, [phase]: steps })} />)}
    {data && <ActionHistory history={history} profiles={profiles} />}
  </>
}

export function RunActions({ value, onChange, profileId }) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState(null)
  useEffect(() => {
    const controller = new AbortController()
    setResult(null)
    api.get('/automation/run-actions', { signal: controller.signal }).then(({ data }) => {
      if (!data?.catalog) throw new Error('No action catalog')
      if (!controller.signal.aborted) setResult({ data })
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ failed: true })
    })
    return () => controller.abort()
  }, [attempt])
  return <section className="min-w-0 space-y-4" aria-label="Run Actions">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold">Run Actions · Experimental</h2>
      <Button type="button" size="sm" variant="outline" disabled={!result} onClick={() => setAttempt(n => n + 1)}>
        <RefreshCw aria-hidden="true" />Refresh aliases and history
      </Button>
    </div>
    {!result && <p role="status" className="text-sm">Loading action settings…</p>}
    {result?.failed && <p className="text-sm text-destructive" role="alert">
      Action mode, aliases and history are unavailable. Check the private settings file and refresh to retry.
    </p>}
    <RunActionEditor value={value} onChange={onChange} profileId={profileId} data={result?.data} />
  </section>
}
