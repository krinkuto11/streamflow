import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'

const live = {
  eac3: 'E-AC-3 (Dolby Digital Plus)', ac3: 'AC-3 (Dolby Digital)', aac: 'AAC',
  aac_latm: 'AAC-LATM', mp2: 'MP2', mp3: 'MP3',
}
const surround = {
  ac4: 'AC-4', mpegh_3d_audio: 'MPEG-H 3D Audio', dts: 'DTS', truehd: 'Dolby TrueHD',
}
const otherFormats = {
  opus: 'Opus', vorbis: 'Vorbis', flac: 'FLAC', alac: 'ALAC', pcm: 'PCM (all variants)', wma: 'WMA (all variants)',
}

export function AudioCodecScoring({ values = {}, onChange }) {
  function fields(group) {
    return <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {Object.entries(group).map(([name, label]) => {
        const id = 'audio-codec-' + name
        return <div className="space-y-1" key={name}>
          <Label htmlFor={id} className="text-xs">{label}</Label>
          <Input id={id} type="number" min="0" max="1" step="0.01" value={values[name] ?? 0}
            onChange={event => {
              const input = event.target.valueAsNumber
              onChange({ ...values, [name]: Number.isFinite(input) ? Math.min(1, Math.max(0, input)) : '' })
            }}
            onBlur={() => { if (values[name] === '') onChange({ ...values, [name]: 0 }) }} />
        </div>
      })}
    </div>
  }
  return <section className="space-y-3 rounded-md border p-3" aria-labelledby="audio-codec-heading">
    <div className="flex items-center justify-between gap-2">
      <h5 id="audio-codec-heading" className="font-medium">Audio codec bonuses</h5>
      <Button type="button" variant="outline" size="sm" onClick={() => onChange({})}>Reset bonuses</Button>
    </div>
    <p className="text-sm text-muted-foreground">
      Add 0 to 1 point for the default audio track, or the first track with an identified codec if no default is marked.
      Zero keeps the score unchanged. Try 0.05 to favour a format when video quality is similar.
      Provider priority and quality requirements still apply.
    </p>
    {fields(live)}
    <details className="space-y-2">
      <summary className="cursor-pointer text-sm">Surround and next-generation formats</summary>
      {fields(surround)}
    </details>
    <details className="space-y-2">
      <summary className="cursor-pointer text-sm">Open, lossless and VOD formats</summary>
      {fields(otherFormats)}
    </details>
    {fields({ other: 'Other / unknown codec' })}
    <p className="text-xs text-muted-foreground">
      Other applies to unlisted or unidentified codecs on a detected track. Streams without audio receive no bonus.
    </p>
  </section>
}
