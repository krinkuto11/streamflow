import { Button } from '@/components/ui/button.jsx'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'

const sports = {
  bitrate: 0.15, resolution: 0.35, fps: 0.4, codec: 0.1, hdr: 0,
  target_fps: 50, bitrate_saturation_kbps: 8000, score_av1: true,
}

export function ProfileScoreOptions({ weights, onChange }) {
  const change = (key, value) => onChange({ ...weights, [key]: value })
  function numberField(key, label, fallback) {
    return <div className="space-y-2">
      <Label htmlFor={key}>{label}</Label>
      <Input id={key} type="number" min="1" step="1" value={weights[key] ?? fallback}
        onChange={event => change(key, event.target.value === '' ? '' : Number(event.target.value))}
        onBlur={() => { if (!(weights[key] > 0)) change(key, fallback) }} />
    </div>
  }
  return <div className="space-y-4">
    <Button type="button" variant="outline" onClick={() => onChange({ ...weights, ...sports })}>Apply sports preset</Button>
    <p className="text-sm text-muted-foreground">Sports assigns 40% to frame rate, 35% to resolution, 15% to bitrate and 10% to codec. The selected stream ordering still applies.</p>
    <div className="grid gap-4 md:grid-cols-2">
      {numberField('target_fps', 'Frame rate for full points (fps)', 60)}
      {numberField('bitrate_saturation_kbps', 'Bitrate for full points (kbps)', 8000)}
    </div>
    <div className="flex items-center gap-2">
      <Checkbox id="score-av1" checked={weights.score_av1 === true} onCheckedChange={value => change('score_av1', value)} />
      <Label htmlFor="score-av1">Give AV1 full codec points</Label>
    </div>
    <div className="flex items-center gap-2">
      <Checkbox id="score-startup" checked={weights.use_startup_time === true} onCheckedChange={value => change('use_startup_time', value)} />
      <Label htmlFor="score-startup">Measure and score video startup time</Label>
    </div>
    {weights.use_startup_time && <>
      {numberField('startup_target_ms', 'Startup target (ms)', 3000)}
      <p className="text-sm text-muted-foreground">Opens one additional connection per checked stream to time the first decoded video frame. Starts above the target reduce the quality score by up to 25%. A missing measurement has no effect.</p>
    </>}
  </div>
}
