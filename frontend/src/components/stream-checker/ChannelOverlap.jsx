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

function OpenPosition({ index, primary }) {
  return <div data-overlap-placeholder="" className="min-w-0 space-y-2 rounded-lg border border-dashed bg-muted/20 p-3 text-xs text-muted-foreground wrap-anywhere">
    <span className="block font-medium">{positions[index]}</span>
    {primary && <span className="block text-sm font-semibold text-foreground"><ChannelName channel={primary} /></span>}
    <span className="block">{index !== 0 ? 'No channel assigned'
      : primary?.channel_name ? 'Channel in progress' : 'Updating channel details'}</span>
  </div>
}

export function ChannelOverlap({ view }) {
  const { overlapChannels: channels, overlapLimit: limit = 2, steadyOverlap, overlapPrimary, preflight } = view
  const notice = preflight && <div role="status" className="rounded-lg border border-primary/40 bg-primary/5 p-3 text-sm wrap-anywhere">
    <strong>Teamarr Preflight · <ChannelName channel={preflight} /></strong>
    <p className="text-xs text-muted-foreground">Event checks have priority between Full Check channels. They do not count toward the Full Check total.</p>
  </div>
  if (!channels) return notice
  if (!channels.length && !steadyOverlap) return <p className="text-xs text-muted-foreground">
    Channel overlap enabled · {limit === 2 ? 'No active pair' : 'No simultaneous measurements · Up to ' + limit + ' channels'}
  </p>
  const measuring = channels.filter(row => row.running > 0).length
  const status = preflight ? 'Waiting for event checks'
    : !channels.length ? (overlapPrimary?.channel_name ? 'Primary channel only' : 'Updating channels')
    : channels.length > 2 ? measuring + ' of ' + channels.length + ' channels measuring'
    : measuring === 2 ? 'Both channels measuring' : measuring === 1 ? 'One channel measuring' : 'No probes running'
  const size = steadyOverlap ? limit : channels.length
  const columns = size === 4 ? '2xl:grid-cols-4' : size === 3 ? 'xl:grid-cols-3' : ''
  return <section aria-label="Channel overlap" className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium">Channel overlap enabled{limit > 2 && ' · Up to ' + limit + ' channels'}</h3>
      <span role="status" className="rounded-md border bg-muted/50 px-2 py-1 text-xs font-medium">
        {status}
      </span>
    </div>
    {notice}
    <div className={'grid gap-3 md:auto-rows-[minmax(15rem,auto)] md:grid-cols-2 ' + columns}>
      {Array.from({ length: size }, (_, index) => {
        const row = channels[index]
        return row
          ? <Channel key={row.channel_id} row={row} index={index} groupSize={size} />
          : <OpenPosition key={'open-' + index} index={index} primary={index === 0 ? overlapPrimary : null} />
      })}
    </div>
    <p className="text-xs text-muted-foreground">
      Waiting streams need capacity. Pending streams are queued or deferred. Finished includes failed checks.
    </p>
  </section>
}
