import { useState } from 'react'
import { AlertCircle, SlidersHorizontal } from 'lucide-react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import {
  applyProviderOverride, prepareProviderOverride, providerChecks, providerNumbers,
  providerRows, providerScopeError, toggleProvider, validateProviderNumber,
} from '@/lib/provider-overrides.js'

const modes = { standard: 'Standard', basic: 'Basic', custom: 'Custom' }

function CustomChecks({ settings, change }) {
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        Inherit and empty fields follow the shared settings, including future changes.
      </p>
      <div className="divide-y">
        {[...providerChecks, ['hardware_acceleration', 'Hardware acceleration']].map(([key, label]) => {
          const hardware = key === 'hardware_acceleration'
          return (
            <div key={key} className="flex items-center justify-between gap-2 py-1.5">
              <Label htmlFor={`provider-${key}`} className="text-xs leading-snug">{label}</Label>
              <select
                id={`provider-${key}`}
                className="h-8 w-28 rounded-md border border-input bg-background px-2 text-xs focus-visible:ring-2 focus-visible:ring-ring"
                value={String(settings[key] ?? '')}
                onChange={event => {
                  const value = event.target.value
                  change(key, value === '' ? undefined : hardware ? value : value === 'true')
                }}
              >
                <option value="">Inherit</option>
                <option value={hardware ? 'configured' : 'true'}>{hardware ? 'Configured' : 'On'}</option>
                <option value={hardware ? 'cpu' : 'false'}>{hardware ? 'CPU only' : 'Off'}</option>
              </select>
            </div>
          )
        })}
      </div>
      <div className="grid grid-cols-3 gap-2">
        {providerNumbers.map(field => {
          const { key, label, min, max } = field
          const valid = validateProviderNumber(settings[key], field)
          return (
            <div key={key} className="flex min-w-0 flex-col justify-end gap-1">
              <Label htmlFor={`provider-${key}`} className="text-xs">{label}</Label>
              <Input
                id={`provider-${key}`} type="number" step="1" min={min} max={max}
                className="h-9 px-2 md:text-xs" placeholder="Inherit"
                value={settings[key] ?? ''} aria-invalid={!valid}
                aria-describedby={valid ? undefined : 'provider-validation'}
                onChange={event => change(key, event.target.value)}
              />
              <span className="text-xs text-muted-foreground">{min}–{max}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function ProviderOverrides({ accounts, scope, overrides = {}, draft, onDraftChange, onChange }) {
  const [query, setQuery] = useState('')
  const [notice, setNotice] = useState('')
  const rows = providerRows(accounts)
  const assignments = overrides.accounts ?? {}
  const assignedIds = Object.keys(assignments)
  const missing = assignedIds.filter(id => !rows.has(id))
  const scopeError = providerScopeError(overrides, scope)
  const visible = [...rows].filter(([id, name]) =>
    `${name} ${id}`.toLowerCase().includes(query.trim().toLowerCase()))
  const { settings = {}, ids = [] } = draft ?? {}
  const { value, error } = prepareProviderOverride(settings)

  function change(key, next) {
    onDraftChange({ ids, settings: { ...settings, [key]: next }, dirty: true })
  }

  function apply() {
    if (error || scopeError || !ids.length || ids.some(id => !rows.has(id))) return
    onChange(applyProviderOverride(overrides, scope, ids, value))
    onDraftChange(null)
    setQuery('')
    setNotice(`${modes[settings.mode]} applied to ${ids.length} ${ids.length === 1 ? 'provider' : 'providers'}. Save Changes to keep this update.`)
  }

  return (
    <section aria-labelledby="provider-overrides-title" className="min-w-0 space-y-3 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <SlidersHorizontal aria-hidden="true" className="size-4 text-muted-foreground" />
        <h3 id="provider-overrides-title" className="text-sm font-semibold">Provider Overrides</h3>
        <Badge variant="secondary" className="ml-auto">{assignedIds.length} {scopeError ? 'inactive' : 'assigned'}</Badge>
      </div>
      <p className="text-xs text-muted-foreground">
        Keep one profile for all providers. Select one or more to change their checks.
        New providers inherit Standard. Assignments follow provider IDs even after a rename.
      </p>
      {scopeError ? (
        <Alert>
          <AlertCircle className="size-4" />
          <AlertTitle>Provider overrides are inactive</AlertTitle>
          <AlertDescription className="space-y-2 text-xs">
            <p>{scopeError}</p>
            {assignedIds.length > 0 && (
              <Button type="button" variant="outline" size="sm" onClick={() => {
                onChange({})
                onDraftChange(null)
                setNotice('Assignments cleared. Save Changes to keep this update.')
              }}>Clear all assignments</Button>
            )}
          </AlertDescription>
        </Alert>
      ) : (
        <>
          {missing.map(id => (
            <div key={id} className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-muted/50 px-2 py-1 text-xs">
              <span>Missing provider · ID {id} · {modes[assignments[id].mode]}</span>
              <Button type="button" variant="ghost" size="sm" aria-label={`Remove missing provider ID ${id}`}
                onClick={() => {
                  onChange(applyProviderOverride(overrides, scope, [id], null))
                  setNotice('Assignment removed. Save Changes to keep this update.')
                }}>Remove</Button>
            </div>
          ))}
          {rows.size > 6 && (
            <Input type="search" className="h-9" aria-label="Filter providers" placeholder="Filter by name or ID"
              value={query} onChange={event => setQuery(event.target.value)} />
          )}
          <div className="max-h-52 divide-y overflow-y-auto rounded-md border">
            {!visible.length && (
              <p className="p-3 text-xs text-muted-foreground">
                {rows.size ? 'No matching providers.' : 'No providers available on this connection.'}
              </p>
            )}
            {visible.map(([id, name]) => {
              const selected = ids.includes(id)
              const mode = assignments[id]?.mode ?? 'standard'
              return (
                <div key={id} className={`flex min-w-0 items-center gap-2 px-2 py-2.5 ${selected ? 'bg-primary/5' : 'hover:bg-muted/50'}`}>
                  <Checkbox id={`provider-account-${id}`} checked={selected} onCheckedChange={() => {
                    setNotice('')
                    onDraftChange(toggleProvider(draft, id, assignments))
                  }} />
                  <Label htmlFor={`provider-account-${id}`} className="min-w-0 flex-1 cursor-pointer break-all text-xs leading-snug">
                    {name} <span className="whitespace-nowrap font-normal text-muted-foreground">· ID {id}</span>
                  </Label>
                  <Badge variant={mode === 'standard' ? 'outline' : 'secondary'}>{modes[mode]}</Badge>
                </div>
              )
            })}
          </div>
          {draft && (
            <div className="space-y-3">
              <p className="text-xs font-medium" aria-live="polite">
                {ids.length} selected{ids.length > 1 && ' · Apply replaces settings for all selected providers.'}
              </p>
              <div role="group" aria-label="Check mode" className="grid grid-cols-3 gap-1 rounded-lg bg-muted p-1">
                {Object.entries(modes).map(([key, label]) => (
                  <Button key={key} type="button" size="sm" variant={settings.mode === key ? 'default' : 'ghost'}
                    className="h-8 px-1 text-xs" aria-pressed={settings.mode === key}
                    onClick={() => change('mode', key)}>{label}</Button>
                ))}
              </div>
              {settings.mode === 'standard' && (
                <p className="text-xs text-muted-foreground">Remove the override and use all shared checks.</p>
              )}
              {settings.mode === 'basic' && (
                <p className="text-xs text-muted-foreground">
                  Sample for 15 seconds. Keep metadata and the shared bitrate recheck setting.
                  Skip checks for blank screens, frozen pictures, silent audio, audio health and missing audio tracks.
                </p>
              )}
              {settings.mode === 'custom' && <CustomChecks settings={settings} change={change} />}
              {error && <p id="provider-validation" role="status" className="text-xs text-muted-foreground">{error}</p>}
              <div className="flex flex-wrap justify-end gap-1">
                <Button type="button" variant="ghost" size="sm" onClick={() => onDraftChange(null)}>Cancel</Button>
                <Button type="button" size="sm" disabled={Boolean(error)} onClick={apply}>Apply to selection</Button>
              </div>
            </div>
          )}
        </>
      )}
      {notice && <p role="status" className="text-xs text-muted-foreground">{notice}</p>}
    </section>
  )
}
