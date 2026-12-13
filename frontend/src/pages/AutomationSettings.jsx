import { NetworkText, EndpointInput } from '@/components/NetworkPrivacy.jsx'
import { useState, useEffect } from 'react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Alert } from '@/components/ui/alert.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import { AlertCircle, CheckCircle2, KeyRound, Loader2, UserRound } from 'lucide-react'
import { Separator } from '@/components/ui/separator.jsx'
import { useToast } from '@/hooks/use-toast.js'
import { automationAPI, dispatcharrAPI, openstreamAPI, sessionSettingsAPI, schedulingAPI } from '@/services/api.js'
import AutomationProfileStudio from '@/components/Automation/AutomationProfileStudio.jsx'
import AutomationPeriods from '@/components/Automation/AutomationPeriods.jsx'
import PlaybackStabilitySettings from '@/components/PlaybackStability.jsx'
import PlaylistRefreshProtection from '@/components/PlaylistRefreshProtection.jsx'
import { saveSettingsSection, SETTINGS_SAVE_DEPENDENCIES } from '@/lib/settings-save.js'

const DEFAULT_UDI_REFRESH_INTERVAL_MINUTES = 240

export default function AutomationSettings({ connectionPage = false }) {
  const [config, setConfig] = useState(null)
  const [dispatcharrConfig, setDispatcharrConfig] = useState(null)
  const [openstreamConfig, setOpenstreamConfig] = useState(null)
  const [testingOpenstream, setTestingOpenstream] = useState(false)
  const [openstreamTestResult, setOpenstreamTestResult] = useState(null)
  const [sessionConfig, setSessionConfig] = useState({ review_duration: 60 })
  const [schedulingConfig, setSchedulingConfig] = useState({
    epg_schedule: { type: 'interval', value: 60 },
    udi_refresh_schedule: { type: 'interval', value: DEFAULT_UDI_REFRESH_INTERVAL_MINUTES },
    enabled: true
  })
  const [testingConnection, setTestingConnection] = useState(false)
  const [connectionTestResult, setConnectionTestResult] = useState(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadedSections, setLoadedSections] = useState({})

  const { toast } = useToast()

  useEffect(() => {
    loadConfig()
  }, [])

  const loadConfig = async () => {
    try {
      setLoading(true)
      const [automationResult, dispatcharrResult, sessionResult, schedulingResult, openstreamResult] = await Promise.allSettled([
        automationAPI.getConfig(),
        dispatcharrAPI.getConfig(),
        sessionSettingsAPI.getSettings(),
        schedulingAPI.getConfig(),
        openstreamAPI.getConfig(),
      ])
      const loaded = {
        automation: automationResult.status === 'fulfilled',
        connection: dispatcharrResult.status === 'fulfilled',
        monitoring: sessionResult.status === 'fulfilled',
        scheduling: schedulingResult.status === 'fulfilled',
        openstream: openstreamResult.status === 'fulfilled',
      }
      setLoadedSections(loaded)
      if (loaded.automation) setConfig(automationResult.value.data)
      if (loaded.connection) {
        setDispatcharrConfig({
          ...dispatcharrResult.value.data,
          auth_mode: dispatcharrResult.value.data?.auth_mode || 'credentials',
          api_key: '',
          password: '',
        })
      }
      if (loaded.openstream) setOpenstreamConfig({ ...openstreamResult.value.data, api_key: '' })
      if (loaded.monitoring) setSessionConfig(sessionResult.value.data)
      if (loaded.scheduling) setSchedulingConfig(schedulingResult.value.data)
      const failed = Object.entries(loaded).filter(([, success]) => !success).map(([section]) => section)
      if (failed.length > 0) {
        toast({
          title: 'Some settings could not load',
          description: `${failed.join(', ')} settings are unavailable. Retry before saving those sections.`,
          variant: 'destructive',
        })
      }
    } catch (err) {
      console.error('Failed to load config:', err)
      toast({
        title: "Error",
        description: "Failed to load configuration",
        variant: "destructive"
      })
    } finally {
      setLoading(false)
    }
  }

  const handleSave = async (section) => {
    const dependencies = SETTINGS_SAVE_DEPENDENCIES[section]
    if (!dependencies || dependencies.some(name => !loadedSections[name])) return
    try {
      setSaving(true)
      const { saved, failed } = await saveSettingsSection(section, {
        automation: config,
        scheduling: schedulingConfig,
        monitoring: sessionConfig,
        connection: dispatcharrConfig,
        openstream: openstreamConfig,
      }, {
        automation: automationAPI,
        scheduling: schedulingAPI,
        monitoring: sessionSettingsAPI,
        connection: dispatcharrAPI,
        openstream: openstreamAPI,
      })
      if (failed.length > 0) {
        toast({
          title: saved.length > 0 ? 'Settings partially saved' : 'Settings not saved',
          description: `${saved.length ? `Saved: ${saved.join(', ')}. ` : ''}Failed: ${failed.join(', ')}. Retry this section.`,
          variant: 'destructive',
        })
        return
      }
      if (section === 'connection') {
        const { data } = await dispatcharrAPI.getConfig()
        setDispatcharrConfig({ ...data, api_key: '', password: '' })
        setConnectionTestResult(null)
      }
      if (section === 'openstream') {
        // The key is write-only: reload to show whether one is now saved.
        const { data } = await openstreamAPI.getConfig()
        setOpenstreamConfig({ ...data, api_key: '' })
      }
      toast({
        title: "Success",
        description: `${section === 'openstream' ? 'OpenStream' : `${section.charAt(0).toUpperCase()}${section.slice(1)}`} settings saved successfully`,
      })
    } catch (err) {
      toast({
        title: "Error",
        description: `Failed to save ${section} settings`,
        variant: "destructive"
      })
    } finally {
      setSaving(false)
    }
  }

  const handleConfigChange = (field, value) => {
    setConfig(prev => ({
      ...prev,
      [field]: value
    }))
  }

  const handleDispatcharrConfigChange = (field, value) => {
    setDispatcharrConfig(prev => ({
      ...prev,
      [field]: value
    }))
  }

  const handleOpenstreamConfigChange = (field, value) => {
    setOpenstreamConfig(prev => ({
      ...prev,
      [field]: value
    }))
  }

  const handleTestOpenstream = async () => {
    try {
      setTestingOpenstream(true)
      setOpenstreamTestResult(null)
      const response = await openstreamAPI.testConnection(openstreamConfig)
      setOpenstreamTestResult({ success: true, message: response.data?.message || 'Connected' })
    } catch (err) {
      setOpenstreamTestResult({
        success: false,
        message: err.response?.data?.error || 'Failed to connect to OpenStream',
      })
    } finally {
      setTestingOpenstream(false)
    }
  }

  const handleSessionConfigChange = (field, value) => {
    setSessionConfig(prev => ({
      ...prev,
      [field]: value
    }))
  }


  const handleGlobalAutomationChange = (field, value) => {
    setConfig(prev => ({
      ...prev,
      [field]: value
    }))
  }

  const handleM3uRefreshWaitChange = (field, value) => {
    setConfig(prev => ({
      ...prev,
      m3u_refresh_wait: {
        ...(prev?.m3u_refresh_wait || {}),
        [field]: value,
      },
    }))
  }

  const handleTestConnection = async () => {
    try {
      setTestingConnection(true)
      setConnectionTestResult(null)

      const response = await dispatcharrAPI.testConnection(dispatcharrConfig)
      setConnectionTestResult({
        success: true,
        message: 'Connection successful!',
        ...response.data
      })

      toast({
        title: "Success",
        description: "Successfully connected to Dispatcharr"
      })
    } catch (err) {
      const errorMsg = err.response?.data?.error || 'Failed to connect to Dispatcharr'
      setConnectionTestResult({
        success: false,
        message: errorMsg
      })
      toast({
        title: "Connection Failed",
        description: errorMsg,
        variant: "destructive"
      })
    } finally {
      setTestingConnection(false)
    }
  }


  if (loading) {
    return (
      <div className="flex items-center justify-center min-h-[400px]">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div>
        <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.16em] text-primary">Configure</div>
        <h1 className="text-3xl font-bold tracking-tight">Settings</h1>
        <p className="text-muted-foreground">
          Configure Dispatcharr connection, automation profiles, and system parameters
        </p>
      </div>

      {Object.values(loadedSections).some(success => !success) && (
        <Alert variant="destructive" className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4" />
            <span>Some settings are unavailable. Saving affected sections is disabled until they load.</span>
          </div>
          <Button type="button" variant="outline" size="sm" onClick={loadConfig}>Retry loading</Button>
        </Alert>
      )}

      <Tabs defaultValue={connectionPage ? "connection" : "periods"} className="w-full">
        <TabsList className="flex h-auto w-full justify-start gap-1 overflow-x-auto p-1">
          <TabsTrigger value="periods" className="shrink-0">Periods</TabsTrigger>
          <TabsTrigger value="automation" className="shrink-0">Profiles</TabsTrigger>
          <TabsTrigger value="scheduling" className="shrink-0">Scheduling</TabsTrigger>
          <TabsTrigger value="monitoring" className="shrink-0">Monitoring</TabsTrigger>
          <TabsTrigger value="connection" className="shrink-0">Connection</TabsTrigger>
        </TabsList>

        <TabsContent value="periods" className="space-y-6">
          <AutomationPeriods />
        </TabsContent>

        <TabsContent value="automation" className="space-y-6">
          <AutomationProfileStudio />
        </TabsContent>

        <TabsContent value="scheduling" className="space-y-6">
          <PlaylistRefreshProtection />
          <Card>
            <CardHeader>
              <CardTitle>Event Scheduling</CardTitle>
              <CardDescription>
                Configure how often to refresh EPG and UDI data from Dispatcharr
              </CardDescription>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 sm:gap-8">
                {/* EPG Refresh — left column */}
                <div className="space-y-2">
                  <Label htmlFor="refresh-interval">EPG Refresh Interval (minutes)</Label>
                  <div className="flex items-center gap-2">
                    <Input
                      id="refresh-interval"
                      type="number"
                      min="1"
                      max="1440"
                      className="max-w-[120px]"
                      value={schedulingConfig?.epg_schedule?.value || 60}
                      onChange={(e) => setSchedulingConfig(prev => ({
                        ...prev,
                        epg_schedule: { type: 'interval', value: parseInt(e.target.value) || 60 }
                      }))}
                    />
                    <span className="text-sm text-muted-foreground">minutes</span>
                  </div>
                </div>

                {/* UDI Cache Refresh — right column */}
                <div className="space-y-2">
                  <Label htmlFor="udi-refresh-interval">UDI Refresh Interval (minutes)</Label>
                  <div className="flex items-center gap-2">
                    <Input
                      id="udi-refresh-interval"
                      type="number"
                      min="0"
                      max="720"
                      step="15"
                      className="max-w-[120px]"
                      value={schedulingConfig?.udi_refresh_schedule?.value ?? 0}
                      onChange={(e) => {
                        const raw = parseInt(e.target.value) || 0
                        const snapped = Math.floor(Math.min(Math.max(raw, 0), 720) / 15) * 15
                        setSchedulingConfig(prev => ({
                          ...prev,
                          udi_refresh_schedule: snapped === 0 ? null : { type: 'interval', value: snapped }
                        }))
                      }}
                    />
                    <span className="text-sm text-muted-foreground">minutes</span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    A zero interval disables automatic UDI cache refresh
                  </p>
                </div>
              </div>
              <div className="flex justify-end pt-4">
                <Button onClick={() => handleSave('scheduling')} disabled={saving || !loadedSections.scheduling || !loadedSections.automation}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Save Settings
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Automation Run Policy</CardTitle>
              <CardDescription>
                Bound automatic catch-up work, missed periods, and event windows
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-6">
              <div className="grid gap-6 md:grid-cols-2">
                <div className="flex items-start justify-between gap-4 rounded-md border p-4">
                  <div className="space-y-1">
                    <Label htmlFor="run-all-due-periods">Run all due periods</Label>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      Off runs only the highest-priority due period per automatic pass. On allows every due period up to the catch-up cap.
                    </p>
                    <div className="flex items-center gap-1.5 text-xs text-amber-600 dark:text-amber-400">
                      <AlertCircle className="h-3.5 w-3.5" />
                      <span>Use with a cap when downtime could queue many periods.</span>
                    </div>
                  </div>
                  <Switch
                    id="run-all-due-periods"
                    checked={Boolean(config?.run_all_due_periods)}
                    onCheckedChange={(checked) => handleGlobalAutomationChange('run_all_due_periods', checked)}
                  />
                </div>

                <div className="space-y-2">
                  <Label htmlFor="catch-up-max-periods">Catch-up cap</Label>
                  <div className="flex items-center gap-2">
                    <Input
                      id="catch-up-max-periods"
                      type="number"
                      min="0"
                      max="50"
                      className="max-w-[120px]"
                      value={config?.catch_up_max_periods_per_cycle || 0}
                      onChange={(e) => handleGlobalAutomationChange(
                        'catch_up_max_periods_per_cycle',
                        Math.max(0, parseInt(e.target.value) || 0)
                      )}
                      disabled={!config?.run_all_due_periods}
                    />
                    <span className="text-sm text-muted-foreground">periods</span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    Applies only when Run all due periods is on. 0 means unlimited; positive values defer extra automatic periods to the next scheduler pass.
                  </p>
                </div>
              </div>

              <div className="grid gap-6 md:grid-cols-2">
                <div className="flex items-start justify-between gap-4 rounded-md border p-4">
                  <div className="space-y-1">
                    <Label htmlFor="maintenance-window-enabled">Maintenance window</Label>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      Automatic runs pause inside this daily window. Manual forced runs still work.
                    </p>
                  </div>
                  <Switch
                    id="maintenance-window-enabled"
                    checked={Boolean(config?.maintenance_window_enabled)}
                    onCheckedChange={(checked) => handleGlobalAutomationChange('maintenance_window_enabled', checked)}
                  />
                </div>
              </div>

              <div className="grid gap-6 md:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="maintenance-window-start">Maintenance start</Label>
                  <Input
                    id="maintenance-window-start"
                    type="time"
                    value={config?.maintenance_window_start || '02:00'}
                    onChange={(e) => handleGlobalAutomationChange('maintenance_window_start', e.target.value || '02:00')}
                    disabled={!config?.maintenance_window_enabled}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="maintenance-window-end">Maintenance end</Label>
                  <Input
                    id="maintenance-window-end"
                    type="time"
                    value={config?.maintenance_window_end || '04:00'}
                    onChange={(e) => handleGlobalAutomationChange('maintenance_window_end', e.target.value || '04:00')}
                    disabled={!config?.maintenance_window_enabled}
                  />
                </div>
              </div>

              <Separator />

              <div className="grid gap-6 md:grid-cols-2">
                <div className="flex items-start justify-between gap-4 rounded-md border p-4">
                  <div className="space-y-1">
                    <Label htmlFor="m3u-refresh-retry-failed">Retry failed M3U providers</Label>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      If Dispatcharr reports failed providers after a refresh request, StreamFlow retries only those providers once before continuing with a partial warning.
                    </p>
                  </div>
                  <Switch
                    id="m3u-refresh-retry-failed"
                    checked={Boolean(config?.m3u_refresh_wait?.retry_failed_providers)}
                    onCheckedChange={(checked) => handleM3uRefreshWaitChange('retry_failed_providers', checked)}
                  />
                </div>

                <div className="space-y-4 rounded-md border p-4">
                  <div className="flex items-start justify-between gap-4">
                    <div className="space-y-1">
                      <Label htmlFor="teamarr-event-window-enabled">Teamarr event window</Label>
                      <p className="text-xs text-muted-foreground leading-relaxed">
                        Defers regular automatic runs around cached Teamarr event start times. Manual forced runs still work.
                      </p>
                    </div>
                    <Switch
                      id="teamarr-event-window-enabled"
                      checked={Boolean(config?.teamarr_event_window_enabled)}
                      onCheckedChange={(checked) => handleGlobalAutomationChange('teamarr_event_window_enabled', checked)}
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-4">
                    <div className="space-y-2">
                      <Label htmlFor="teamarr-event-window-before">Pause before event start</Label>
                      <div className="flex items-center gap-2">
                        <Input
                          id="teamarr-event-window-before"
                          type="number"
                          min="0"
                          max="1440"
                          value={config?.teamarr_event_window_before_minutes ?? 30}
                          onChange={(e) => handleGlobalAutomationChange(
                            'teamarr_event_window_before_minutes',
                            Math.max(0, parseInt(e.target.value) || 0)
                          )}
                          disabled={!config?.teamarr_event_window_enabled}
                        />
                        <span className="text-sm text-muted-foreground">min</span>
                      </div>
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="teamarr-event-window-after">Continue pause after start</Label>
                      <div className="flex items-center gap-2">
                        <Input
                          id="teamarr-event-window-after"
                          type="number"
                          min="0"
                          max="1440"
                          value={config?.teamarr_event_window_after_minutes ?? 10}
                          onChange={(e) => handleGlobalAutomationChange(
                            'teamarr_event_window_after_minutes',
                            Math.max(0, parseInt(e.target.value) || 0)
                          )}
                          disabled={!config?.teamarr_event_window_enabled}
                        />
                        <span className="text-sm text-muted-foreground">min</span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <div className="flex justify-end pt-2">
                <Button onClick={() => handleSave('scheduling')} disabled={saving || !loadedSections.scheduling || !loadedSections.automation}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Save Settings
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="monitoring" className="space-y-6">
          <PlaybackStabilitySettings />
          <Card>
            <CardHeader>
              <CardTitle>Monitoring Settings</CardTitle>
              <CardDescription>
                Configure thresholds and timings for stream monitoring
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="review_duration">Review Duration (seconds)</Label>
                <Input
                  id="review_duration"
                  type="number"
                  min="1"
                  value={sessionConfig?.review_duration || 60}
                  onChange={(e) => handleSessionConfigChange('review_duration', parseInt(e.target.value))}
                />
                <p className="text-sm text-muted-foreground">
                  Time a stream must remain in "Review" state with good score before becoming "Stable". Default: 60s.
                </p>
              </div>
              <div className="flex justify-end pt-4">
                <Button onClick={() => handleSave('monitoring')} disabled={saving || !loadedSections.monitoring}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Save Settings
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="connection" className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle>Dispatcharr Connection</CardTitle>
              <CardDescription>
                Configure connection settings to the Dispatcharr API
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="base_url">Base URL</Label>
                <EndpointInput
                  id="base_url"
                  type="url"
                  value={dispatcharrConfig?.base_url || ''}
                  onChange={(e) => handleDispatcharrConfigChange('base_url', e.target.value)}
                  placeholder="http://localhost:9191"
                />
              </div>

              <div className="space-y-2">
                <Label>Authentication</Label>
                <div className="grid grid-cols-2 rounded-md border bg-muted/30 p-1">
                  <Button
                    type="button"
                    variant={(dispatcharrConfig?.auth_mode || 'credentials') === 'credentials' ? 'default' : 'ghost'}
                    className="h-9"
                    disabled={dispatcharrConfig?.api_key_managed_externally}
                    onClick={() => handleDispatcharrConfigChange('auth_mode', 'credentials')}
                  >
                    <UserRound className="mr-2 h-4 w-4" />
                    User / Pass
                  </Button>
                  <Button
                    type="button"
                    variant={dispatcharrConfig?.auth_mode === 'api_key' ? 'default' : 'ghost'}
                    className="h-9"
                    onClick={() => handleDispatcharrConfigChange('auth_mode', 'api_key')}
                  >
                    <KeyRound className="mr-2 h-4 w-4" />
                    API Key
                  </Button>
                </div>
              </div>

              {dispatcharrConfig?.auth_mode === 'api_key' ? (
                <div className="space-y-2">
                  <Label htmlFor="api_key">API Key</Label>
                  {dispatcharrConfig?.api_key_managed_externally && (
                    <p className="text-sm text-muted-foreground">
                      Managed externally. Update DISPATCHARR_API_KEY or its secret file and restart the container if needed.
                    </p>
                  )}
                  <Input
                    id="api_key"
                    type="password"
                    disabled={dispatcharrConfig?.api_key_managed_externally}
                    value={dispatcharrConfig?.api_key || ''}
                    onChange={(e) => handleDispatcharrConfigChange('api_key', e.target.value)}
                    placeholder={dispatcharrConfig?.has_api_key ? 'Enter a new API key to replace the saved key' : 'Enter API key'}
                  />
                </div>
              ) : (
                <div className="space-y-2">
                  <Label htmlFor="username">Username</Label>
                  <Input
                    id="username"
                    type="text"
                    value={dispatcharrConfig?.username || ''}
                    onChange={(e) => handleDispatcharrConfigChange('username', e.target.value)}
                    placeholder="admin"
                  />
                </div>
              )}

              {dispatcharrConfig?.auth_mode !== 'api_key' && (
              <div className="space-y-2">
                <Label htmlFor="password">Password</Label>
                {dispatcharrConfig?.password_managed_externally && (
                  <p className="text-sm text-muted-foreground">
                    Managed externally. Update DISPATCHARR_PASS or its secret file and restart the container if needed.
                  </p>
                )}
                <Input
                  id="password"
                  type="password"
                  disabled={dispatcharrConfig?.password_managed_externally}
                  value={dispatcharrConfig?.password || ''}
                  onChange={(e) => handleDispatcharrConfigChange('password', e.target.value)}
                  placeholder={dispatcharrConfig?.has_password ? '••••••••' : 'Enter password'}
                />
              </div>
              )}

              <Separator />

              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="stream-fetch-page-size">Stream fetch page size</Label>
                  <Input
                    id="stream-fetch-page-size"
                    type="number"
                    min="100"
                    max="10000"
                    step="100"
                    value={dispatcharrConfig?.stream_fetch_page_size || 1000}
                    onChange={(e) => handleDispatcharrConfigChange('stream_fetch_page_size', parseInt(e.target.value) || 1000)}
                  />
                </div>

                <div className="space-y-2">
                  <Label htmlFor="stream-fetch-max-workers">Stream fetch max workers</Label>
                  <Input
                    id="stream-fetch-max-workers"
                    type="number"
                    min="1"
                    max="20"
                    value={dispatcharrConfig?.stream_fetch_max_workers || 10}
                    onChange={(e) => handleDispatcharrConfigChange('stream_fetch_max_workers', parseInt(e.target.value) || 10)}
                  />
                </div>
              </div>

              <div className="flex items-center gap-2 pt-2">
                <Button
                  onClick={handleTestConnection}
                  disabled={testingConnection}
                  variant="outline"
                >
                  {testingConnection && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Test Connection
                </Button>
                {connectionTestResult && (
                  <div className="flex items-center gap-2">
                    {connectionTestResult.success ? (
                      <>
                        <CheckCircle2 className="h-4 w-4 text-green-600" />
                        <span className="text-sm text-green-600"><NetworkText>{connectionTestResult.message}</NetworkText></span>
                      </>
                    ) : (
                      <>
                        <AlertCircle className="h-4 w-4 text-destructive" />
                        <span className="text-sm text-destructive"><NetworkText>{connectionTestResult.message}</NetworkText></span>
                      </>
                    )}
                  </div>
                )}
              </div>
              <div className="flex justify-end pt-4">
                <Button onClick={() => handleSave('connection')} disabled={saving || !loadedSections.connection}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Save Settings
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>OpenStream</CardTitle>
              <CardDescription>
                API key for monitoring sessions of type OpenStream. Each stream's OpenStream server is taken from its
                stream URL; the key is sent to its API. Create it in OpenStream under Settings → API Keys. Stream
                playback never needs it.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="openstream_api_key">API Key</Label>
                {openstreamConfig?.api_key_managed_externally ? (
                  <p className="text-sm text-muted-foreground">
                    Set by the OPENSTREAM_API_KEY environment variable (or its _FILE variant).
                  </p>
                ) : (
                  <div className="flex gap-2">
                    <Input
                      id="openstream_api_key"
                      type="password"
                      autoComplete="off"
                      value={openstreamConfig?.api_key || ''}
                      onChange={(e) => handleOpenstreamConfigChange('api_key', e.target.value)}
                      placeholder={openstreamConfig?.has_api_key ? 'Enter a new API key to replace the saved key' : 'Enter API key'}
                    />
                    {openstreamConfig?.has_api_key && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => setOpenstreamConfig(prev => ({ ...prev, api_key: '', clear_api_key: !prev?.clear_api_key }))}
                      >
                        {openstreamConfig?.clear_api_key ? 'Keep key' : 'Remove key'}
                      </Button>
                    )}
                  </div>
                )}
                {openstreamConfig?.clear_api_key && (
                  <p className="text-sm text-destructive">The saved key will be removed when you save.</p>
                )}
              </div>

              <div className="space-y-2">
                <Label htmlFor="openstream_test_url">Server URL (for testing)</Label>
                <EndpointInput
                  id="openstream_test_url"
                  type="url"
                  value={openstreamConfig?.test_url || ''}
                  onChange={(e) => handleOpenstreamConfigChange('test_url', e.target.value)}
                  placeholder="http://openstream:6878"
                />
                <p className="text-sm text-muted-foreground">
                  Only used by Test Connection. A stream URL from that server works too.
                </p>
              </div>

              <div className="flex items-center gap-2 pt-2">
                <Button onClick={handleTestOpenstream} disabled={testingOpenstream || !loadedSections.openstream} variant="outline">
                  {testingOpenstream && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Test Connection
                </Button>
                {openstreamTestResult && (
                  <div className="flex items-center gap-2">
                    {openstreamTestResult.success ? (
                      <>
                        <CheckCircle2 className="h-4 w-4 text-green-600" />
                        <span className="text-sm text-green-600"><NetworkText>{openstreamTestResult.message}</NetworkText></span>
                      </>
                    ) : (
                      <>
                        <AlertCircle className="h-4 w-4 text-destructive" />
                        <span className="text-sm text-destructive"><NetworkText>{openstreamTestResult.message}</NetworkText></span>
                      </>
                    )}
                  </div>
                )}
              </div>
              <div className="flex justify-end pt-4">
                <Button onClick={() => handleSave('openstream')} disabled={saving || !loadedSections.openstream}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Save Settings
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  )
}
