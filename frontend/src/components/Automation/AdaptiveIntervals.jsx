import { useId } from 'react'
import { Input } from '@/components/ui/input.jsx'
import { Switch } from '@/components/ui/switch.jsx'

// These are editor suggestions. Opening or saving an existing profile must not
// add the policy unless the operator changes it.
const suggested = { enabled: false, stable_hours: 12, full_hours: 24 }

export function withAdaptiveIntervals(profile, changes) {
  const checking = profile.stream_checking || {}
  return {
    ...profile,
    stream_checking: {
      ...checking,
      adaptive_intervals: { ...suggested, ...checking.adaptive_intervals, ...changes },
    },
  }
}

export function intervalError({ stable_hours: stable, full_hours: full }) {
  if (!Number.isInteger(stable) || stable < 3 || stable > 72) return 'Enter 3 to 72 whole hours for stable sources.'
  if (!Number.isInteger(full) || full < 6 || full > 168) return 'Enter 6 to 168 whole hours for a complete check.'
  if (stable > full) return 'The complete check interval must be at least as long as the stable source interval.'
  return null
}

export function AdaptiveIntervals({ profile, onChange }) {
  const id = useId()
  const checking = profile.stream_checking || {}
  const settings = checking.adaptive_intervals || suggested
  const applicable = checking.check_all_streams === true
  const update = changes => onChange(withAdaptiveIntervals(profile, changes))
  const error = intervalError(settings)

  return <section className="space-y-3 rounded-lg border p-4 text-sm" aria-labelledby={id + '-title'}>
    <div className="flex items-start gap-3">
      <Switch id={id} checked={settings.enabled === true} onCheckedChange={enabled => update({ enabled })}
        aria-describedby={id + '-description'} disabled={!applicable && !settings.enabled} />
      <div>
        <label id={id + '-title'} htmlFor={id} className="cursor-pointer font-medium">Adaptive check intervals</label>
        <p id={id + '-description'} className="mt-1 text-muted-foreground">
          Scheduled Full Checks can reuse a backup source after two healthy measurements.
          New, problematic and first-ranked sources stay on the normal schedule.
        </p>
      </div>
    </div>
    {!applicable && <p className="text-muted-foreground">
      Turn on Check All Streams in Channel to use adaptive intervals. Targeted checks stay unchanged.
    </p>}
    {(settings.enabled || error) && <>
      <div className="grid gap-3 sm:grid-cols-2">
        {[
          ['stable_hours', 'Maximum age for stable sources (hours)', 3, 72],
          ['full_hours', 'Complete check interval (hours)', 6, 168],
        ].map(([key, label, min, max]) => <label key={key} className="flex min-w-0 flex-col justify-end gap-1">
          <span>{label}</span>
          <Input type="number" min={min} max={max} step="1" value={settings[key] ?? ''}
            aria-invalid={Boolean(error)} aria-describedby={error ? id + '-error' : undefined}
            onChange={event => update({ [key]: event.target.value === '' ? '' : Number(event.target.value) })} />
          <span className="text-xs text-muted-foreground">{min}–{max} hours</span>
        </label>)}
      </div>
      {error && <p id={id + '-error'} className="text-destructive" role="alert">{error}</p>}
      <p className="text-muted-foreground">
        {checking.grace_period && 'The 2h Grace Period still applies until a deadline is due. '}
        The next scheduled check after a deadline measures due sources, subject to viewer and capacity limits.
        Run a manual Full Check to bypass these intervals.
      </p>
    </>}
  </section>
}
