import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { automationAPI } from '@/services/api.js'
import { prepareSilentAudioSettings } from '@/lib/silent-audio.js'
import { ScoreReport } from './ScoreReport.jsx'
import { reliabilityError } from './ReliabilitySettings.jsx'

// Each response belongs to exactly one set of channels, profile and draft.
// Hide a previous result during render, even before effect cleanup has run.
function useScoreRequest(key, attempt, list = false) {
  const [result, setResult] = useState(null)
  useEffect(() => {
    if (!key) return
    const controller = new AbortController()
    const options = { signal: controller.signal }
    const request = list ? automationAPI.getScoreChannels(options) : automationAPI.previewScores(JSON.parse(key), options)
    request.then(({ data }) => {
      if (!Array.isArray(data?.channels)) throw new Error()
      if (!controller.signal.aborted) setResult({ key, attempt, channels: data.channels })
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ key, attempt, failed: true })
    })
    return () => controller.abort()
  }, [key, attempt, list])
  return key && result?.key === key && result.attempt === attempt ? result : null
}

function LoadState({ result, retry }) {
  if (!result) return <p role="status">Reading saved measurements…</p>
  if (result.failed) return <div role="alert" className="flex items-center justify-between gap-2">
    <span>Could not load the saved data. Check your selection and profile settings.</span>
    <Button type="button" variant="outline" size="sm" onClick={retry}>Retry</Button>
  </div>
  if (!result.channels.length) return <p>No channels available.</p>
  return null
}

export function ChannelScoreExplanation({ channelId, runId }) {
  const [open, setOpen] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const result = useScoreRequest(open && JSON.stringify({
    channel_ids: [channelId], ...(runId ? { run_id: runId } : {}),
  }), attempt)
  return <details className="rounded-lg border p-3 text-sm" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">Explain this ranking</summary>
    {open && <div className="mt-3 space-y-3">
      <LoadState result={result} retry={() => setAttempt(n => n + 1)} />
      {result?.channels?.map(channel => <ScoreReport key={channel.channel_id} channel={channel} />)}
    </div>}
  </details>
}

function ChannelPicker({ channels, selection, setSelection }) {
  const [search, setSearch] = useState('')
  const mask = useNetworkText()
  const matches = channels.filter(({ id, name }) => (mask(name || 'Channel') + ' #' + id)
    .toLowerCase().includes(search.trim().toLowerCase()))
  const toggle = id => setSelection(selection.includes(id)
    ? selection.filter(value => value !== id) : [...selection, id])
  return <fieldset className="min-w-0 space-y-2">
    <legend className="mb-1 font-medium">Select channels ({selection.length} of 20)</legend>
    <Input type="search" value={search} onChange={event => setSearch(event.target.value)}
      aria-label="Search channels for score preview" placeholder="Search channels by name or ID" />
    <div className="max-h-44 divide-y overflow-auto rounded-md border">
      {matches.map(({ id, name }) => <label key={id} className="flex cursor-pointer items-center gap-2 p-2 wrap-anywhere">
        <input type="checkbox" checked={selection.includes(id)} onChange={() => toggle(id)}
          disabled={selection.length >= 20 && !selection.includes(id)} />
        {mask(name || 'Channel')} (#{id})
      </label>)}
      {!matches.length && <p className="p-2">No matching channels.</p>}
    </div>
    {selection.length > 0 && <div className="flex flex-wrap gap-1">
      {selection.map(id => <Button key={id} size="sm" type="button" variant="secondary"
        aria-label={'Remove channel #' + id} onClick={() => toggle(id)}>#{id} ×</Button>)}
    </div>}
  </fieldset>
}

export function draftRequest(profileId, profile, selection, reliability = false) {
  const { settings, error } = prepareSilentAudioSettings(profile.stream_checking)
  const issue = error || reliabilityError(settings)
  if (issue) return { error: issue }
  return { key: JSON.stringify({
    channel_ids: selection,
    ...(reliability ? { reliability_preview: true } : {}),
    ...(profileId && profileId !== 'new' ? { profile_id: profileId } : {}),
    draft: { stream_checking: settings, scoring_weights: profile.scoring_weights },
  }) }
}

export function ScorePreview({ profileId, profile, pendingOverrides }) {
  const [open, setOpen] = useState(false)
  const [selection, setSelection] = useState([])
  const [attempt, setAttempt] = useState(0)
  const [request, setRequest] = useState(null)
  const choices = useScoreRequest(open && 'channels', attempt, true)
  const { key, error } = draftRequest(profileId, profile, selection, request?.reliability)
  const issue = pendingOverrides ? 'Apply or cancel pending provider overrides before previewing.' : error
  const active = open && !issue && selection.length > 0 && request?.key === key
  const report = useScoreRequest(active && key, request?.attempt)
  const compare = reliability => setRequest(previous => ({
    key: draftRequest(profileId, profile, selection, reliability).key,
    attempt: (previous?.attempt || 0) + 1, reliability,
  }))
  const disabled = !selection.length || !!issue || (active && !report)
  return <details id="score-preview" className="scroll-mt-24 rounded-lg border bg-muted/20 p-4 text-sm"
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">Preview scores and stream order</summary>
    {open && <div className="mt-3 space-y-3">
      <p className="text-muted-foreground">Compare saved settings and your draft on the same measurements.
        No streams are opened. Your profile and Dispatcharr assignments stay unchanged.</p>
      <LoadState result={choices} retry={() => setAttempt(n => n + 1)} />
      {!!choices?.channels?.length && <>
        <ChannelPicker channels={choices.channels} selection={selection} setSelection={setSelection} />
        {issue && <p role="alert">{issue}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" size="sm" onClick={() => compare(false)} disabled={disabled}>Compare scores</Button>
          <Button type="button" size="sm" variant="outline" onClick={() => compare(true)}
            disabled={disabled} aria-describedby="reliability-preview-help">Preview reliability</Button>
          {request && !active && !issue && <span role="status">Settings or selection changed. Compare again.</span>}
        </div>
        <p id="reliability-preview-help" className="text-xs text-muted-foreground">
          Preview reliability compares the same draft with reliability off and on. It leaves the profile switch unchanged.
        </p>
        {active && <LoadState result={report} retry={() => compare(request.reliability)} />}
        {report?.channels?.map(channel => <ScoreReport key={channel.channel_id} channel={channel}
          preview saved={profileId !== 'new'} />)}
      </>}
    </div>}
  </details>
}
