import { useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2, RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { settingsSections } from '@/lib/settings-draft.js'

const sectionLabels = sections => sections.map(key => settingsSections[key]).join(', ')

export function ResetSetting({ label, value, defaultValue, onReset, disabled = false }) {
  const hint = typeof defaultValue === 'boolean' ? (defaultValue ? 'On' : 'Off') : defaultValue
  return <div className="flex items-center gap-2 text-xs text-muted-foreground">
    Default {hint}
    <Button type="button" variant="ghost" size="sm" className="h-8 px-2 text-xs"
      disabled={disabled || value === defaultValue} onClick={() => onReset(defaultValue)}
      aria-label={'Reset ' + label + ' to ' + hint}>
      <RotateCcw className="mr-1 h-3 w-3" aria-hidden="true" /> Reset
    </Button>
  </div>
}

export function ConnectionCheck({ test, config, changed, label }) {
  const result = test.result
  const Icon = result?.success ? CheckCircle2 : AlertCircle
  return <div className="flex flex-wrap items-center gap-3 border-t pt-4">
    <Button type="button" onClick={() => test.test(config)} disabled={test.pending || !config || config.clear_api_key}
      aria-label={'Test Connection to ' + label} variant="outline">
      {test.pending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
      Test Connection
    </Button>
    <div role="status" className="min-w-0 flex-1 text-sm">
      {result ? (
        <div className={'flex items-center gap-2 wrap-anywhere ' + (result.success ? 'text-green-700 dark:text-green-400' : 'text-destructive')}>
          <Icon className="h-4 w-4 shrink-0" />
          <NetworkText>{result.message || (result.success ? 'Connection successful' : 'Connection failed')}</NetworkText>
        </div>
      ) : <span>{test.pending ? 'Testing…' : test.stale ? 'Settings changed. Test again.' : 'Not tested'}</span>}
      <p className="text-xs text-muted-foreground">{changed ? 'Unsaved changes' : 'Using saved settings'}</p>
    </div>
  </div>
}

export function SaveFeedback({ feedback }) {
  if (!feedback) return null
  return <div role="status" className="space-y-1 rounded-lg border p-3 text-sm">
    {feedback.saved.length > 0 && <p>Saved {sectionLabels(feedback.saved)}.</p>}
    {feedback.failed.length > 0 && <p className="text-destructive">Could not save {sectionLabels(feedback.failed)}. Review and retry the pending changes.</p>}
    {feedback.refreshFailed.length > 0 && <p className="text-destructive">Saved but could not reload {sectionLabels(feedback.refreshFailed)}. Retry loading to verify the saved credentials.</p>}
  </div>
}

export function SettingsSaveBar({ changes, dirty, saving, errors, discard, save }) {
  const [review, setReview] = useState(false)
  return <div className="sticky bottom-20 z-20 space-y-3 rounded-xl border border-primary/40 bg-card p-3 text-card-foreground shadow-lg lg:bottom-4">
    {errors.length > 0 && <div role="alert" className="text-sm text-destructive">{errors.map(error => <p key={error}>{error}</p>)}</div>}
    {review && <ul id="settings-preview" className="max-h-[30vh] space-y-2 overflow-auto text-sm">
      {changes.map(({ section, field, label, from, to }) => (
        <li key={section + '.' + field} className="flex flex-wrap justify-between gap-2 border-b pb-2">
          <span>{settingsSections[section]} · {label}</span>
          <span className="text-muted-foreground">{from === null || to === null ? 'Value hidden' : from + ' → ' + to}</span>
        </li>
      ))}
    </ul>}
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <p className="text-sm font-semibold">{changes.length} unsaved {changes.length === 1 ? 'change' : 'changes'}</p>
        <p className="text-xs text-muted-foreground">{sectionLabels(dirty)}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" aria-expanded={review} aria-controls={review ? 'settings-preview' : undefined}
          onClick={() => setReview(!review)}>{review ? 'Hide Changes' : 'Review Changes'}</Button>
        <Button type="button" size="sm" variant="outline" disabled={saving} onClick={discard}>Discard</Button>
        <Button type="button" size="sm" disabled={saving || errors.length > 0} onClick={save}>
          {saving && <Loader2 className="mr-1 h-4 w-4 animate-spin" />} Save Changes
        </Button>
      </div>
    </div>
  </div>
}
