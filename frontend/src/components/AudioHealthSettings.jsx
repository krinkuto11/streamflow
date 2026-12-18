import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'

const checks = [
  {
    id: 'audio_health_stereo_enabled',
    label: 'One-sided stereo silence',
    help: 'Flag a left or right channel that stays at or below −50 dBFS while the other peaks above −40 dBFS. Only applies to stereo tracks.',
    initial: true,
  },
  {
    id: 'audio_health_levels_enabled',
    label: 'Mean and peak levels',
    help: 'Warn if the highest track mean is below −40 or above −9 dBFS, or a peak reaches 0 dBFS.',
    initial: true,
  },
  {
    id: 'audio_health_lufs_enabled',
    label: 'Integrated loudness (LUFS)',
    help: 'Measure loudness over this sample. Uses additional CPU. No loudness warning.',
    initial: false,
  },
]

function Option({ id, label, help, checked, onChange }) {
  return (
    <div className="flex items-center gap-3">
      <Switch id={id} checked={checked} aria-describedby={`${id}-help`}
        onCheckedChange={value => onChange(id, value)} />
      <div className="space-y-1">
        <Label htmlFor={id} className="cursor-pointer">{label}</Label>
        <p id={`${id}-help`} className="text-xs text-muted-foreground">{help}</p>
      </div>
    </div>
  )
}

export function AudioHealthSettings({ settings, onChange }) {
  const enabled = settings.audio_health_enabled === true
  const selected = ({ id, initial }) => (settings[id] ?? initial) === true
  return (
    <div className="space-y-3 rounded-md bg-muted/50 p-3">
      <Option id="audio_health_enabled" label="Audio health" checked={enabled} onChange={onChange}
        help="Report Only. Review fresh samples of at least 3 seconds in Changelog. These checks decode audio during Quality Checks and never change ranking or remove streams." />
      {enabled && (
        <div className="space-y-3 border-l pl-3">
          {checks.map(check => <Option key={check.id} {...check} checked={selected(check)} onChange={onChange} />)}
          {!checks.some(selected) && (
            <p className="text-xs text-muted-foreground" role="status">No audio health checks selected.</p>
          )}
        </div>
      )}
    </div>
  )
}
