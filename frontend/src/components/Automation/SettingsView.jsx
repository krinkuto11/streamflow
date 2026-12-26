import { useState } from 'react'
import { useLocation } from 'react-router-dom'
import { Check } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'

const key = 'streamflow.settings.view'
const modes = ['Basic', 'Advanced']

function readMode() {
  try {
    return window.localStorage.getItem(key) === 'Basic' ? 'Basic' : 'Advanced'
  } catch {
    return 'Advanced'
  }
}

export function useSettingsView(target) {
  const location = useLocation()
  const [preference, setPreference] = useState(readMode)
  const [selection, setSelection] = useState(null)
  const [validation, setValidation] = useState(null)
  // Reveal the precise field on each incoming search or recommendation link.
  // An explicit choice on this page takes precedence until the next navigation.
  const reveal = preference === 'Basic' && (validation === location.key || Boolean(target && selection !== location.key))
  const basic = preference === 'Basic' && !reveal
  function select(mode) {
    if (!modes.includes(mode)) return
    setValidation(null)
    setSelection(location.key)
    setPreference(mode)
    try { window.localStorage.setItem(key, mode) } catch { /* Session-only when storage is blocked. */ }
  }
  return { basic, select, reveal, showFields: () => setValidation(location.key) }
}

export function SettingsView({ view, children, disabled }) {
  const { basic, select, reveal } = view
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border bg-card p-3">
    <div role="group" aria-label="Settings view" className="inline-flex gap-1 rounded-lg bg-muted p-1">
      {modes.map(mode => {
        const chosen = basic === (mode === 'Basic')
        return <Button type="button" key={mode} variant={chosen ? 'default' : 'ghost'}
          disabled={disabled} aria-pressed={chosen} className="min-h-10 gap-1.5 px-3" onClick={() => select(mode)}>
          {chosen && <Check className="size-4" aria-hidden="true" />}{mode}
        </Button>
      })}
    </div>
    <div className="min-w-0 flex-1 basis-64 text-sm text-muted-foreground" role="status">
      {reveal ? 'Advanced controls opened temporarily. Your preferred view is still Basic.'
        : basic ? <>{children} Hidden options keep their values.</>
          : 'All options are visible. Choose Basic for common settings and guidance.'}
    </div>
  </div>
}

export const guidance = {
  general: 'Start with an hourly guide refresh. Increase the interval if the guide rarely changes.',
  connection: 'Use the Dispatcharr address reachable from the container. Test the connection before saving.',
  automation: 'Create a profile first. Then assign it to channels in a period and check the schedule.',
  'run-policy': 'Start with one due period per pass. Use a maintenance window to protect busy hours.',
  monitoring: 'Keep playback recording off until you need session history. Recording alone does not change scoring.',
  'system-health': 'Review the local checks first. Run extended tests when no checks or viewers are active.',
}

export function existingChannelChecks(defaults, saved) {
  // The checker only removes on explicit opt-in. Creation defaults must not
  // activate removal when editing an older profile or duplicating it.
  return { ...defaults, enabled: false, ...saved, remove_dead_streams: saved?.remove_dead_streams === true }
}

export function profilePayload(draft, baseline) {
  if (!baseline) return draft
  const { original, rendered } = baseline
  const payload = { ...draft }
  for (const section of ['scoring_weights', 'stream_checking', 'stream_matching', 'm3u_update', 'channel_visibility_automation']) {
    // Never persist editor suggestions in place of inherited global weights or
    // previously absent settings. A changed set of weights is a profile override.
    const changed = Object.entries(draft[section] || {}).filter(([field, value]) =>
      JSON.stringify(value) !== JSON.stringify(rendered[section]?.[field]))
    if (!changed.length) {
      if (Object.hasOwn(original, section)) payload[section] = original[section]
      else delete payload[section]
    } else if (section !== 'scoring_weights') {
      payload[section] = { ...original[section], ...Object.fromEntries(changed) }
    }
  }
  return payload
}

export function ActivePolicies({ checking }) {
  const enabled = [
    checking?.adaptive_intervals?.enabled && 'Adaptive intervals',
    checking?.reliability_enabled && 'Reliability scoring',
    checking?.silent_audio_check_enabled && (checking.silent_audio_action === 'remove'
      ? 'Confirmed silent streams can be removed even when dead stream removal is off'
      : checking.silent_audio_action === 'demote' ? 'Silent audio detection (demote)' : 'Silent audio detection (report only)'),
    Object.keys(checking?.provider_overrides?.accounts || {}).length > 0 && 'Provider overrides',
  ].filter(Boolean)
  if (!enabled.length) return null
  return <p className="rounded-md border bg-muted/40 p-3 text-sm">
    <strong>Enabled in Advanced</strong> · {enabled.join(' · ')}
  </p>
}
