import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion.jsx'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { PagedCards } from './CheckerActions.jsx'
import {
  getProfileSlotDisplay, getProfileSlotMatrixRows, getProviderCapacityExplanationDisplay, getProviderWaitReasonDisplay,
} from '@/lib/provider-progress-display.js'

const states = {
  waiting_provider_limit: 'Waiting', checking: 'Active', pending: 'Pending',
  attention: 'Needs attention', complete: 'Complete', idle: 'Idle',
}

function Counters({ values }) {
  return <dl className="grid grid-cols-2 gap-2 text-xs">
    {Object.entries(values).map(([label, count]) => <div key={label}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-medium tabular-nums">{count ?? 'N/A'}</dd>
    </div>)}
  </dl>
}

function ProviderCards({ providers }) {
  return <PagedCards items={providers} size={6} label="Account progress">
    {provider => {
      const capacity = getProviderCapacityExplanationDisplay(provider)
      const wait = getProviderWaitReasonDisplay(provider)
      const slots = (provider.profile_slots || []).map(getProfileSlotDisplay)
      const cause = wait?.text || capacity?.text
      const status = states[provider.state] || 'Unknown'
      return <ResultCard key={provider.account_id ?? provider.name}
        title={<NetworkText>{provider.name || 'Unknown account'}</NetworkText>}
        status={<Badge variant={provider.state === 'attention' ? 'destructive' : 'secondary'}>{status}</Badge>}
        reason={<>
          {cause && <div className="font-medium text-foreground"><NetworkText>{cause}</NetworkText></div>}
          <div className="text-xs tabular-nums">
            {provider.checking ?? 0} checking · {provider.waiting ?? 0} waiting · {provider.finished ?? 0}/{provider.total ?? 0} done
          </div>
        </>}
        summary="Account details">
        <Counters values={{
          'Account ID': provider.account_id, Pending: provider.pending, Completed: provider.completed,
          Incomplete: provider.incomplete, Skipped: provider.skipped, Failed: provider.failed,
        }} />
        {capacity?.text && capacity.text !== cause && <p><NetworkText>{capacity.text}</NetworkText></p>}
        {capacity?.detail && capacity.detail !== capacity.text &&
          <p className="text-xs text-muted-foreground"><NetworkText>{capacity.detail}</NetworkText></p>}
        {slots.length > 0 && <ul className="divide-y text-xs">
          {slots.map(slot => <li className="py-2" key={slot.id ?? slot.name}>
            <NetworkText>{slot.text}</NetworkText> · {slot.status}
            {slot.sharedRoute && <p className="text-muted-foreground">{slot.sharedRouteLabel}</p>}
          </li>)}
        </ul>}
      </ResultCard>
    }}
  </PagedCards>
}

export function ProfileCards({ rows }) {
  return <PagedCards items={rows} label="Profile Matrix">
    {slot => <ResultCard key={slot.key}
      title={<NetworkText>{slot.name}</NetworkText>}
      status={<Badge variant="secondary">{slot.status}</Badge>}
      reason={<>
        <div><NetworkText>{slot.accountName}</NetworkText></div>
        <p className="text-xs">{slot.routeUnavailableHint || `${slot.usageText} used · ${slot.freeText}`}</p>
        {slot.sharedRoute && <p className="text-xs">{slot.sharedRouteLabel}</p>}
      </>}
      summary="Profile details">
      <Counters values={{
        'Profile ID': slot.id, 'Account ID': slot.accountId, 'Used / Limit': slot.usageText,
        Free: slot.availableText, 'Real viewers': slot.realViewers, Checking: slot.checking,
        'Shadow watchers': slot.shadowWatchers, 'Teamarr preflight': slot.teamarrPreflight,
        'Quality checks': slot.qualityChecks,
      }} />
    </ResultCard>}
  </PagedCards>
}

export function ProviderProgress({ providers: providerProgress, summary: providerSummary, compact }) {
  const privateText = useNetworkText()
  if (!providerProgress.length) return null
  const profileMatrixRows = getProfileSlotMatrixRows(providerProgress)
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        <div className="rounded-md border px-3 py-2">
          <div className="text-xs text-muted-foreground">Accounts</div>
          <div className="text-lg font-semibold">{providerSummary.total_providers || providerProgress.length}</div>
        </div>
        <div className="rounded-md border px-3 py-2">
          <div className="text-xs text-muted-foreground">Checking</div>
          <div className="text-lg font-semibold">{providerSummary.checking_streams || 0}</div>
        </div>
        <div className="rounded-md border px-3 py-2">
          <div className="text-xs text-muted-foreground">Waiting</div>
          <div className="text-lg font-semibold text-amber-600 dark:text-amber-400">{providerSummary.waiting_streams || 0}</div>
        </div>
        <div className="rounded-md border px-3 py-2">
          <div className="text-xs text-muted-foreground">Skipped</div>
          <div className="text-lg font-semibold">{providerSummary.skipped_streams || 0}</div>
        </div>
      </div>
      {compact ? <ProviderCards providers={providerProgress} /> :
      <div className="hidden overflow-hidden rounded-md border md:block">
        <div className="grid grid-cols-[minmax(0,1fr)_4rem_4rem_5rem] items-center gap-4 bg-muted px-3 py-2 text-xs font-medium uppercase text-muted-foreground">
          <span>Account</span>
          <span className="justify-self-end text-right">Checking</span>
          <span className="justify-self-end text-right">Waiting</span>
          <span className="justify-self-end text-right">Done</span>
        </div>
        <div className="divide-y">
          {providerProgress.map((provider) => {
            const finishedPercent = provider.total > 0 ? Math.round((provider.finished / provider.total) * 100) : 0
            const waitReason = getProviderWaitReasonDisplay(provider)
            const profileSlots = (provider.profile_slots || []).map(getProfileSlotDisplay)
            const capacityExplanation = getProviderCapacityExplanationDisplay(provider)
            return (
              <div key={provider.account_id ?? provider.name} className="grid grid-cols-[minmax(0,1fr)_4rem_4rem_5rem] items-center gap-4 px-3 py-2 text-sm">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium" title={privateText(provider.name)}><NetworkText>{provider.name}</NetworkText></span>
                    {provider.state === 'waiting_provider_limit' && (
                      <Badge variant="outline" className="border-amber-500/40 bg-amber-100 text-[10px] text-amber-800 dark:bg-amber-900/30 dark:text-amber-300">
                        Waiting
                      </Badge>
                    )}
                    {provider.state === 'checking' && (
                      <Badge variant="secondary" className="text-[10px] bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-300">
                        Active
                      </Badge>
                    )}
                    {waitReason && (
                      <Badge
                        variant="outline"
                        className="shrink-0 text-[10px] text-muted-foreground"
                        title={privateText(waitReason.title)}
                      >
                        {waitReason.text}
                      </Badge>
                    )}
                  </div>
                  <div className="mt-1 h-1.5 rounded-full bg-muted">
                    <div className="h-1.5 rounded-full bg-primary" style={{ width: `${finishedPercent}%` }} />
                  </div>
                  {profileSlots.length > 0 && (
                    <div className="mt-1 flex flex-wrap gap-1">
                      {profileSlots.slice(0, 5).map((slot) => (
                        <span
                          key={slot.id ?? slot.name}
                          className={`max-w-48 truncate rounded border px-1.5 py-0.5 text-[10px] leading-none ${
                            slot.full
                              ? 'border-amber-500/40 bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
                              : slot.checking > 0
                                ? 'border-blue-500/30 bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300'
                                : 'border-border text-muted-foreground'
                          }`}
                          title={privateText(slot.title)}
                        >
                          {privateText(slot.text)}
                        </span>
                      ))}
                      {profileSlots.length > 5 && (
                        <span className="rounded border px-1.5 py-0.5 text-[10px] leading-none text-muted-foreground">
                          +{profileSlots.length - 5}
                        </span>
                      )}
                    </div>
                  )}
                  {capacityExplanation && (
                    <div
                      className="mt-1 max-w-full text-[10px] leading-snug text-muted-foreground"
                      title={privateText(capacityExplanation.title)}
                    >
                      <span className="font-medium text-foreground/80">{privateText(capacityExplanation.text)}</span>
                      {capacityExplanation.detail && (
                        <span className="ml-1">{privateText(capacityExplanation.detail)}</span>
                      )}
                    </div>
                  )}
                </div>
                <span className="justify-self-end text-right font-mono tabular-nums">{provider.checking}</span>
                <span className="justify-self-end text-right font-mono tabular-nums text-amber-600 dark:text-amber-400">{provider.waiting}</span>
                <span className="justify-self-end text-right font-mono tabular-nums">{provider.finished}/{provider.total}</span>
              </div>
            )
          })}
        </div>
      </div>}
      {profileMatrixRows.length > 0 && (
        <Accordion type="single" collapsible className="rounded-md border px-3">
          <AccordionItem value="profile-slot-matrix" className="border-b-0">
            <AccordionTrigger className="min-h-11 gap-2 rounded-md py-3 text-sm hover:no-underline focus-visible:outline-ring">
              <span className="flex min-w-0 flex-wrap items-center gap-2">
                <span className="font-medium">Profile Matrix</span>
                <Badge variant="secondary" className="shrink-0 text-[10px]">
                  {profileMatrixRows.length} profiles
                </Badge>
              </span>
            </AccordionTrigger>
            <AccordionContent>
              {compact ? <ProfileCards rows={profileMatrixRows} /> :
              <div className="hidden overflow-x-auto pb-3 md:block">
                <table aria-label="Profile Matrix" className="w-full min-w-[760px] text-sm">
                  <thead className="border-b text-xs uppercase text-muted-foreground">
                    <tr>
                      <th className="px-2 py-2 text-left font-medium">Account</th>
                      <th className="px-2 py-2 text-left font-medium">Profile</th>
                      <th className="px-2 py-2 text-right font-medium">ID</th>
                      <th className="px-2 py-2 text-right font-medium">Used / Limit</th>
                      <th className="px-2 py-2 text-right font-medium">Real Viewers</th>
                      <th className="px-2 py-2 text-right font-medium">Checking</th>
                      <th className="px-2 py-2 text-right font-medium">Free</th>
                      <th className="px-2 py-2 text-left font-medium">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {profileMatrixRows.map((slot) => (
                      <tr key={slot.key}>
                        <td className="max-w-48 truncate px-2 py-2" title={privateText(slot.accountName)}>
                          <NetworkText>{slot.accountName}</NetworkText>
                        </td>
                        <td className="max-w-[18rem] px-2 py-2 font-medium" title={privateText(slot.title)}>
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className="truncate">{privateText(slot.name)}</span>
                            {slot.sharedRoute && (
                              <Badge
                                variant="outline"
                                className="shrink-0 text-[9px] font-normal text-muted-foreground"
                              >
                                {slot.sharedRouteLabel}
                              </Badge>
                            )}
                          </div>
                        </td>
                        <td className="px-2 py-2 text-right font-mono tabular-nums text-muted-foreground">
                          {slot.id ?? 'N/A'}
                        </td>
                        <td className="px-2 py-2 text-right font-mono tabular-nums">
                          {slot.usageText}
                        </td>
                        <td className="px-2 py-2 text-right font-mono tabular-nums">
                          {slot.realViewers}
                        </td>
                        <td className="px-2 py-2 text-right font-mono tabular-nums">
                          {slot.checking}
                        </td>
                        <td className="px-2 py-2 text-right font-mono tabular-nums">
                          {slot.availableText}
                        </td>
                        <td className="px-2 py-2">
                          <Badge
                            variant="outline"
                            className={`text-[10px] ${
                              slot.routeUnavailable
                                ? 'border-amber-500/40 bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
                                : slot.full
                                ? 'border-amber-500/40 bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
                                : slot.checking > 0
                                  ? 'border-blue-500/30 bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300'
                                  : 'text-muted-foreground'
                            }`}
                            title={privateText(slot.routeUnavailableHint || slot.title)}
                          >
                            {slot.status}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>}
            </AccordionContent>
          </AccordionItem>
        </Accordion>
      )}
    </div>
  )
}
