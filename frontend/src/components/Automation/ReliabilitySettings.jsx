import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'

export function reliabilityError(checking = {}) {
  const { reliability_enabled: enabled = false, reliability_weight: weight = 0.1,
    reliability_min_checks: minimum = 5 } = checking
  if (typeof enabled !== 'boolean') return 'Select whether to apply reliability scoring.'
  if (!Number.isInteger(minimum) || minimum < 5 || minimum > 30) return 'Enter a whole number from 5 to 30 for the minimum measured checks.'
  if (!Number.isFinite(weight) || weight < 0 || weight > 0.25) return 'Enter a maximum reliability deduction from 0 to 25%.'
  return null
}

export function withReliabilitySetting(profile, key, value) {
  return { ...profile, stream_checking: { ...profile.stream_checking, [key]: value } }
}

function openPreview() {
  const panel = document.getElementById('score-preview')
  if (!panel) return
  panel.open = true
  panel.querySelector('summary')?.focus()
  panel.scrollIntoView({ block: 'start' })
}

export function ReliabilitySettings({ profile, onChange }) {
  const checking = profile.stream_checking
  const update = (key, value) => onChange(withReliabilitySetting(profile, key, value))
  const weight = checking.reliability_weight ?? 0.1
  return <section className="space-y-3 rounded-lg border p-4" aria-labelledby="reliability-title">
    <h4 id="reliability-title" className="font-semibold">Stream reliability</h4>
    <p className="text-sm text-muted-foreground">Compare rankings before enabling this rule. Scores can decrease
      after repeated quality checks. Skips, possible event placeholders and shared failures provide no evidence
      against a source.</p>
    <Button type="button" size="sm" variant="outline" aria-controls="score-preview"
      onClick={openPreview}>Open score preview</Button>
    <div className="grid gap-3 md:grid-cols-2">
      <div className="space-y-2">
        <Label htmlFor="reliability-min">Minimum measured checks (5–30)</Label>
        <Input type="number" id="reliability-min" min={5} max={30} step={1}
          value={checking.reliability_min_checks ?? 5}
          onChange={event => update('reliability_min_checks', event.target.value === '' ? '' : Number(event.target.value))} />
      </div>
      <div className="space-y-2">
        <Label htmlFor="reliability-weight">Maximum deduction (0–25%)</Label>
        <Input type="number" id="reliability-weight" min={0} max={25} step="any"
          value={weight === '' ? '' : Number((weight * 100).toPrecision(12))}
          onChange={event => update('reliability_weight', event.target.value === '' ? '' : Number(event.target.value) / 100)} />
      </div>
    </div>
    <p className="text-xs text-muted-foreground" id="reliability-help">
      Uses up to 64 recent Full Check and batch reports from the last 7 days.
      {profile.scoring_weights?.use_playback_stability
        ? ' Playback Stability already contributes to the quality score, so reliability uses measured checks alone.'
        : ' With at least 600 seconds and 60 playback samples, Playback Stability and measured checks contribute equally. Otherwise only measured checks contribute.'}
    </p>
    <div className="flex items-center gap-2">
      <Switch id="reliability-enable" checked={checking.reliability_enabled === true}
        aria-describedby="reliability-help" onCheckedChange={enabled => update('reliability_enabled', enabled)} />
      <Label htmlFor="reliability-enable">Apply reliability scoring when this profile is saved</Label>
    </div>
  </section>
}
