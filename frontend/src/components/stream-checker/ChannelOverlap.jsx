import { useId } from 'react'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'

const phaseLabels = {
  queued: 'Queued',
  awaiting_validation: 'Awaiting validation',
  rechecking: 'Rechecking',
  loop_testing: 'Testing for loops',
  saving: 'Saving results',
  waiting_for_pair: 'Waiting for paired channel',
}
const counters = [
  ['running', 'Running'], ['waiting', 'Waiting'], ['pending', 'Pending'],
  ['finished', 'Finished'], ['skipped', 'Skipped'], ['total', 'Total'],
]
const positions = ['Primary channel', 'Second channel', 'Third channel', 'Fourth channel']

function phaseLabel(row, groupSize) {
  if (row.phase === 'waiting_for_pair' && groupSize > 2) return 'Waiting for other channels'
  if (row.phase === 'measuring') {
    if (row.running) return 'Measuring'
    if (row.waiting) return 'Waiting for capacity'
    return row.pending ? 'Preparing checks' : 'No probes running'
  }
  return Object.hasOwn(phaseLabels, row.phase) ? phaseLabels[row.phase] : 'Phase unavailable'
}

export function ChannelName({ channel }) {
  return <><NetworkText interactive={false}>{channel.channel_name || 'Channel'}</NetworkText> (#{channel.channel_id})</>
}

function Channel({ row, index, groupSize }) {
  const name = useId()
  return <article aria-labelledby={name}
    className="min-w-0 space-y-3 rounded-lg border bg-card p-3 text-card-foreground wrap-anywhere">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <h4 id={name} className="min-w-0 text-sm font-semibold">
        <span className="mb-1 block text-xs font-medium text-muted-foreground">{positions[index]}</span>
        <ChannelName channel={row} />
      </h4>
      <span className="rounded-md bg-muted px-2 py-1 text-xs font-medium">{phaseLabel(row, groupSize)}</span>
    </div>
    <dl className="grid grid-cols-3 gap-x-1 gap-y-2 text-xs tabular-nums">
      {counters.map(([key, label]) => <div key={key} className="min-w-0">
        <dt className="text-muted-foreground">{label}</dt>
        <dd className="text-sm font-semibold">{row[key]}</dd>
      </div>)}
    </dl>
    {row.waiting > 0 && row.wait && <p className="text-xs text-muted-foreground">{row.wait}</p>}
    {row.running > 0 && <div className="space-y-1 border-t pt-2 text-xs">
      <p className="font-medium">Running by account</p>
      {row.accounts.length ? <ul className="space-y-1">
        {row.accounts.map((account, index) => <li key={account.account_id ?? 'unknown-' + index}
          className="flex items-start justify-between gap-2">
          <span className="min-w-0">
            <NetworkText interactive={false}>{account.name || (account.account_id ? 'Account' : 'Unknown account')}</NetworkText>
            {account.account_id && ' (#' + account.account_id + ')'}
          </span>
          <strong className="shrink-0 tabular-nums">{account.running} running</strong>
        </li>)}
      </ul> : <p className="text-muted-foreground">Account breakdown unavailable.</p>}
    </div>}
  </article>
}

export function ChannelOverlap({ channels, limit = 2 }) {
  if (!channels) return null
  if (!channels.length) return <p className="text-xs text-muted-foreground">
    Channel overlap enabled · {limit === 2 ? 'No active pair' : 'No simultaneous measurements · Up to ' + limit + ' channels'}
  </p>
  const measuring = channels.filter(row => row.running > 0).length
  const status = channels.length > 2 ? measuring + ' of ' + channels.length + ' channels measuring'
    : measuring === 2 ? 'Both channels measuring' : measuring === 1 ? 'One channel measuring' : 'No probes running'
  const columns = channels.length === 4 ? '2xl:grid-cols-4' : channels.length === 3 ? 'xl:grid-cols-3' : ''
  return <section aria-label="Channel overlap" className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium">Channel overlap enabled{limit > 2 && ' · Up to ' + limit + ' channels'}</h3>
      <span role="status" className="rounded-md border bg-muted/50 px-2 py-1 text-xs font-medium">
        {status}
      </span>
    </div>
    <div className={'grid gap-3 md:grid-cols-2 ' + columns}>
      {channels.map((row, index) => <Channel key={row.channel_id} row={row} index={index} groupSize={channels.length} />)}
    </div>
    <p className="text-xs text-muted-foreground">
      Waiting streams need capacity. Pending streams are queued or deferred. Finished includes failed checks.
    </p>
  </section>
}
