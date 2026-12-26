import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { ResetSetting } from './SettingsFeedback.jsx'

export function SettingField({ id, label, value, defaultValue, onChange, hint, type = 'number', disabled, ...props }) {
  const resolved = value ?? defaultValue
  const toggle = typeof defaultValue === 'boolean'
  return <div className="space-y-2">
    <div className="flex items-center justify-between gap-2">
      <Label htmlFor={id}>{label}</Label>
      {toggle && <Switch id={id} disabled={disabled} checked={resolved} onCheckedChange={onChange} />}
    </div>
    {!toggle && <Input id={id} type={type} className="max-w-44" value={resolved} disabled={disabled} {...props}
      onChange={event => {
        const raw = event.target.value
        onChange(type === 'number' && raw !== '' ? Number(raw) : raw)
      }} />}
    {hint && <p className="text-xs leading-relaxed text-muted-foreground">{hint}</p>}
    <ResetSetting label={label} value={resolved} defaultValue={defaultValue} disabled={disabled} onReset={onChange} />
  </div>
}

export function RefreshIntervals({ data, edit, basic }) {
  return <Card>
    <CardHeader>
      <CardTitle>Data refresh</CardTitle>
      <CardDescription>Refresh EPG and cached Dispatcharr data. Configure automatic checks under Run Policy.</CardDescription>
    </CardHeader>
    <CardContent className="grid gap-6 sm:grid-cols-2">
      <SettingField id="refresh-interval" label="EPG refresh interval (minutes)" defaultValue={60}
        min={1} max={1440} value={data.epg_schedule?.value}
        onChange={value => edit('scheduling', { epg_schedule: { type: 'interval', value } })} />
      {!basic && <SettingField id="udi-refresh-interval" label="UDI refresh interval (minutes)" defaultValue={240}
        min={0} max={720} step={15} value={data.udi_refresh_schedule?.value ?? 0}
        hint="Use 15-minute increments. Zero turns off automatic cache refresh."
        onChange={value => edit('scheduling', { udi_refresh_schedule: value === 0 ? null : { type: 'interval', value } })} />}
    </CardContent>
  </Card>
}

export function RunPolicy({ data, edit, basic }) {
  const bind = field => ({ value: data[field], onChange: value => edit('automation', { [field]: value }) })
  return <Card>
    <CardHeader>
      <CardTitle>Automation Run Policy</CardTitle>
      <CardDescription>Manage catch-up work and windows when automatic checks should wait. Manual forced runs bypass these windows.</CardDescription>
    </CardHeader>
    <CardContent className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <SettingField id="run-all-due-periods" label="Run all due periods" defaultValue={false} {...bind('run_all_due_periods')}
          hint="When off, each automatic pass runs only the highest-priority due period." />
        <SettingField id="catch-up-max-periods" label="Catch-up cap" min={0} max={50} defaultValue={0} {...bind('catch_up_max_periods_per_cycle')}
          disabled={!data.run_all_due_periods} hint="Requires Run all due periods. Zero allows unlimited catch-up." />
      </div>
      {data.run_all_due_periods && !data.catch_up_max_periods_per_cycle && <p role="status" className="text-sm text-amber-700 dark:text-amber-400">
        After downtime every due period may start in one pass. Set a cap to defer extra periods.
      </p>}
      <div className="space-y-3 border-t pt-4">
        {!basic && <SettingField id="allow-channel-overlap" label="Channel overlap (experimental)" defaultValue={false}
          {...bind('allow_channel_overlap')}
          hint="Use free provider slots for the next channel during Full Checks. Playback has priority. Dashboard and Stream Checker → Current Progress show which accounts are measuring each channel. Turn off to process one channel at a time." />}
        {basic && data.allow_channel_overlap && <p className="text-sm">Experimental channel overlap is enabled in Advanced.</p>}
        <SettingField id="maintenance-window-enabled" label="Maintenance window" defaultValue={false} {...bind('maintenance_window_enabled')}
          hint="Pause automatic runs during the same time window each day." />
        <div className="grid gap-4 sm:grid-cols-2">
          <SettingField id="maintenance-window-start" label="Maintenance start" type="time" defaultValue="02:00"
            disabled={!data.maintenance_window_enabled} {...bind('maintenance_window_start')} />
          <SettingField id="maintenance-window-end" label="Maintenance end" type="time" defaultValue="04:00"
            disabled={!data.maintenance_window_enabled} {...bind('maintenance_window_end')} />
        </div>
      </div>
      <div className="space-y-3 border-t pt-4">
        <SettingField id="teamarr-event-window-enabled" label="Teamarr event window" defaultValue={false} {...bind('teamarr_event_window_enabled')}
          hint="Delay regular automatic runs around cached Teamarr event starts." />
        <div className="grid gap-4 sm:grid-cols-2">
          <SettingField id="teamarr-event-window-before" label="Pause before event start (minutes)" defaultValue={30}
            min={0} max={1440} disabled={!data.teamarr_event_window_enabled} {...bind('teamarr_event_window_before_minutes')} />
          <SettingField id="teamarr-event-window-after" label="Continue pause after start (minutes)" defaultValue={10}
            min={0} max={1440} disabled={!data.teamarr_event_window_enabled} {...bind('teamarr_event_window_after_minutes')} />
        </div>
      </div>
      <div className="border-t pt-4" hidden={basic}>
        <SettingField id="m3u-refresh-retry-failed" label="Retry failed M3U providers" defaultValue={false}
          value={data.m3u_refresh_wait?.retry_failed_providers}
          hint="Retry only providers reported as failed by Dispatcharr once before continuing with a partial warning."
          onChange={value => edit('automation', { m3u_refresh_wait: { ...data.m3u_refresh_wait, retry_failed_providers: value } })} />
      </div>
    </CardContent>
  </Card>
}
