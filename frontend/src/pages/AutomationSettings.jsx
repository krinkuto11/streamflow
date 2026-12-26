import { Link, useLocation, useNavigate } from 'react-router-dom'
import { AlertCircle, CalendarClock, ChevronRight, Loader2 } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Alert } from '@/components/ui/alert.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import AutomationProfileStudio from '@/components/Automation/AutomationProfileStudio.jsx'
import AutomationPeriods from '@/components/Automation/AutomationPeriods.jsx'
import PlaybackStabilitySettings from '@/components/PlaybackStability.jsx'
import PlaylistRefreshProtection from '@/components/PlaylistRefreshProtection.jsx'
import SystemHealth from '@/components/SystemHealth.jsx'
import Connections from '@/components/Automation/Connections.jsx'
import SettingsSearch from '@/components/Automation/SettingsSearch.jsx'
import { SettingsView, guidance, useSettingsView } from '@/components/Automation/SettingsView.jsx'
import { RefreshIntervals, RunPolicy, SettingField } from '@/components/Automation/SettingsFields.jsx'
import { SaveFeedback, SettingsSaveBar } from '@/components/Automation/SettingsFeedback.jsx'
import { useSettingsDraft } from '@/hooks/use-settings-draft.js'
import { useSettingTarget } from '@/hooks/use-setting-target.js'
import { settingsLocation, settingsTabs } from '@/lib/settings-navigation.js'
import { settingsSections } from '@/lib/settings-draft.js'

export default function AutomationSettings({ connectionOnly = false }) {
  const { hash } = useLocation()
  const navigate = useNavigate()
  const destination = settingsLocation(hash)
  const { tab, pane, target } = destination
  const view = useSettingsView(target || destination.pick)
  const state = useSettingsDraft()
  const { draft, edit, unavailable, loading, saving, feedback, dirty, loadMissing } = state
  const profileTab = tab === 'automation' && pane === 'profiles'
  useSettingTarget(profileTab ? null : target, !loading)
  const selectTab = id => navigate('/settings#' + id, { preventScrollReset: true })

  if (loading && !Object.keys(draft).length) {
    return <div className="flex min-h-[400px] items-center justify-center" role="status" aria-label="Loading settings">
      <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
    </div>
  }

  return <div className="min-w-0 space-y-5">
    <div className="grid items-center gap-4 xl:grid-cols-2">
      <div>
        <h1 className="text-3xl font-bold tracking-tight">Settings</h1>
        <p className="text-sm text-muted-foreground">Manage connections, automation and system health.</p>
      </div>
      {!connectionOnly && <SettingsSearch />}
    </div>
    <SettingsView view={view} disabled={saving}>{guidance[tab]}</SettingsView>
    {unavailable.length > 0 && (
      <Alert variant="destructive" className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <AlertCircle className="h-4 w-4" />
          <span>Could not load {unavailable.map(key => settingsSections[key]).join(', ')}. These sections cannot be edited.</span>
        </div>
        <Button type="button" disabled={saving || loading} variant="outline" size="sm" onClick={loadMissing}>Retry loading</Button>
      </Alert>
    )}
    <SaveFeedback feedback={feedback} />
    <Tabs value={tab} onValueChange={selectTab} activationMode="manual" className="w-full">
      <TabsList aria-label="Settings" className="grid h-auto w-full grid-cols-2 gap-1 p-1 sm:grid-cols-3 xl:grid-cols-6">
        {Object.entries(settingsTabs).map(([id, label]) => (
          <TabsTrigger key={id} className="min-h-10" value={id} disabled={connectionOnly && !['connection', 'system-health'].includes(id)}>
            {label}
          </TabsTrigger>
        ))}
      </TabsList>
      <fieldset disabled={saving} className="min-w-0">
        <TabsContent value="general" className="space-y-4">
          {draft.scheduling && <RefreshIntervals data={draft.scheduling} edit={edit} basic={view.basic} />}
          <Link to="/scheduling" className="flex items-center gap-4 rounded-lg border p-4 hover:bg-muted">
            <CalendarClock className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="flex-1"><strong>EPG event scheduling</strong>
              <span className="block text-sm text-muted-foreground">Schedule channel checks before broadcasts and manage auto-create rules.</span>
            </span>
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </TabsContent>
        <TabsContent value="connection" className="space-y-4">
          <Connections draft={draft} edit={edit} tests={state.tests} dirty={dirty} basic={view.basic} />
        </TabsContent>
        <TabsContent value="automation">
          <Tabs value={pane} onValueChange={selectTab} activationMode="manual">
            <TabsList aria-label="Automation">
              <TabsTrigger value="periods">Periods</TabsTrigger>
              <TabsTrigger value="profiles">Profiles</TabsTrigger>
            </TabsList>
            <TabsContent value="periods"><AutomationPeriods destination={destination} /></TabsContent>
            <TabsContent value="profiles"><AutomationProfileStudio destination={destination} /></TabsContent>
          </Tabs>
        </TabsContent>
        <TabsContent value="run-policy" className="space-y-4">
          {draft.automation && <RunPolicy data={draft.automation} edit={edit} basic={view.basic} />}
          <div id="playlist-protection" tabIndex={-1}><PlaylistRefreshProtection /></div>
        </TabsContent>
        <TabsContent value="monitoring" className="space-y-4">
          {draft.monitoring && <Card>
            <CardHeader><CardTitle>Monitoring Settings</CardTitle></CardHeader>
            <CardContent>
              <SettingField id="review_duration" label="Review duration (seconds)" min={1} defaultValue={60}
                value={draft.monitoring.review_duration}
                hint="How long a stream must maintain a good score in Review before becoming Stable."
                onChange={value => edit('monitoring', { review_duration: value })} />
            </CardContent>
          </Card>}
          {draft.playback && <PlaybackStabilitySettings config={draft.playback} revision={state.playbackRevision} basic={view.basic}
            onChange={values => edit('playback', values)} />}
        </TabsContent>
      </fieldset>
      <TabsContent value="system-health"><SystemHealth localOnly={connectionOnly} /></TabsContent>
    </Tabs>
    {dirty.length > 0 && <SettingsSaveBar {...state} />}
  </div>
}
