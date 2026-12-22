import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { isSilentAudioFieldValid, silentAudioActions, silentAudioFields, silentAudioFieldValue } from '@/lib/silent-audio.js'

const actionHelp = {
  report_only: 'Record results in Changelog. Silence leaves ranking and channel membership unchanged.',
  demote: 'Move confirmed streams to the end of the channel. Stream limits still apply.',
  remove: 'Remove confirmed streams from the channel even when Remove Dead Streams From Channel is off.',
}

export function SilentAudioSettings({ settings, onChange }) {
  const enabled = settings.silent_audio_check_enabled === true
  const action = Object.hasOwn(silentAudioActions, settings.silent_audio_action) ? settings.silent_audio_action : 'report_only'
  return (
    <div className="space-y-3 rounded-md bg-muted/50 p-3">
      <div className="flex items-center gap-3">
        <Switch
          id="silent_audio_check_enabled"
          checked={enabled}
          aria-describedby="silent-audio-help"
          onCheckedChange={value => onChange('silent_audio_check_enabled', value)}
        />
        <div className="space-y-1">
          <Label htmlFor="silent_audio_check_enabled" className="cursor-pointer">Detect silent audio</Label>
          <p id="silent-audio-help" className="text-xs text-muted-foreground">
            Check every audio track during Quality Checks. Only fresh, complete measurements with silence on all tracks count.
          </p>
        </div>
      </div>
      {enabled && (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            {silentAudioFields.map(field => {
              const { id, label, min, max, scale = 1, step = 1 } = field
              const valid = isSilentAudioFieldValid(settings, field)
              return (
                <div key={id} className="flex flex-col justify-end gap-1">
                  <Label htmlFor={id} className="text-xs">{label}</Label>
                  <Input
                    id={id} type="number" min={min} max={max} step={step}
                    aria-invalid={!valid}
                    aria-describedby={valid ? undefined : `${id}-error`}
                    value={silentAudioFieldValue(settings, field)}
                    onChange={event => onChange(id, event.target.value === '' ? '' : Number(event.target.value) / scale)}
                  />
                  {!valid && <p className="text-xs text-destructive" id={`${id}-error`}>Enter {min} to {max}{step === 1 && ' in whole numbers'}.</p>}
                </div>
              )
            })}
          </div>
          <p className="text-xs text-muted-foreground">
            Only quiet intervals at least as long as Minimum silence count toward each track’s silent share.
            Set Confirmations to the number of consecutive silent checks required before acting.
          </p>
          <div className="space-y-1.5">
            <Label htmlFor="silent_audio_action">Action on confirmed silence</Label>
            <Select value={action} onValueChange={value => onChange('silent_audio_action', value)}>
              <SelectTrigger id="silent_audio_action" aria-describedby="silent-audio-action-help">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {Object.entries(silentAudioActions).map(([id, label]) => (
                  <SelectItem key={id} value={id}>{label}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p id="silent-audio-action-help" className="text-xs text-muted-foreground" aria-live="polite">
              {actionHelp[action]}
              {action === 'remove' && ' Enable Allow Automatic Revive to restore removed streams after a fresh check detects sound.'}
            </p>
          </div>
        </>
      )}
    </div>
  )
}
