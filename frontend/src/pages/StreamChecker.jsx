import { useCompactView } from '@/hooks/use-compact-view.js'
import { ConfirmClear } from '@/components/stream-checker/CheckerActions.jsx'
import { DeadStreamsPanel } from '@/components/stream-checker/DeadStreamsPanel.jsx'
import { ProviderProgress } from '@/components/stream-checker/ProviderCards.jsx'
import { StreamProgress } from '@/components/stream-checker/StreamProgress.jsx'
import { NetworkText, useNetworkText } from '@/components/NetworkPrivacy.jsx'
import { useState, useEffect, useReducer } from 'react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Progress } from '@/components/ui/progress.jsx'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { Separator } from '@/components/ui/separator.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select.jsx'
import { useRunStatus } from '@/components/Dashboard/RunStatus.jsx'
import { useToast } from '@/hooks/use-toast.js'
import { streamCheckerAPI, deadStreamsAPI, channelsAPI } from '@/services/api.js'
import { formatDuration } from '@/lib/time-format.js'
import { getExternalStaleDiagnosticsDisplay } from '@/lib/external-stale-diagnostics-display.js'
import { getQueueEtaDisplay } from '@/lib/queue-eta-display.js'
import { getCurrentProgressDisplay } from '@/lib/stream-checker-progress-display.js'
import { streamCheckerConfigReducer } from '@/lib/stream-checker-config.js'
import { selectParallelCheckProgress } from '@/lib/parallel-check-progress.js'
import { getHardwareAnalysisPathDisplay, getHardwareOperatorNote, getHardwareRuntimeDeviceLabel } from '@/lib/hardware-status-display.js'
import { getParallelProgressBadgeText } from '@/lib/provider-progress-display.js'
import {
  Activity,
  CheckCircle2,
  PlayCircle,
  Loader2,
  Settings,
  AlertCircle,
  ShieldAlert,
  ShieldCheck,
  Info,
  List,
  Save
} from 'lucide-react'

import { useLocation } from 'react-router-dom'
import { useSettingTarget } from '@/hooks/use-setting-target.js'
import { SettingsView, useSettingsView } from '@/components/Automation/SettingsView.jsx'
import { checkerFields, findSection } from '@/lib/settings-navigation.js'

const DEAD_STREAMS_PER_PAGE = 20
const checkerMenu = 'max-w-[calc(100vw-2rem)] wrap-anywhere max-md:[&_[role=option]]:min-h-11'
// Expand the switch hit area to 44px without stretching the track or thumb.
const touchSwitch = 'relative max-md:after:absolute max-md:after:inset-x-0 max-md:after:-inset-y-2.5'

export default function StreamChecker() {
  const privateText = useNetworkText()
  const compact = useCompactView()
  const { streamCheckerStatus: status, refresh, loading: statusLoading, view } = useRunStatus()
  const ordinaryProgress = status?.progress
  const [selectedCheckChannel, setSelectedCheckChannel] = useState(null)
  const parallelChecks = status?.parallel_checks || []
  const progress = selectParallelCheckProgress(parallelChecks, ordinaryProgress, selectedCheckChannel)
  const [{ config, draft }, dispatchConfig] = useReducer(streamCheckerConfigReducer, { config: null, draft: null })
  const [hardwareStatus, setHardwareStatus] = useState(null)
  const [loading, setLoading] = useState(true)
  const [actionLoading, setActionLoading] = useState('')
  const configEditing = draft !== null
  const target = useLocation().hash.slice(1)
  const linkedTab = findSection(checkerFields, target)
  const settingsView = useSettingsView(linkedTab && target)
  useSettingTarget(linkedTab && target, !loading && !statusLoading && Boolean(config), 'checker-configuration')
  const editedConfig = draft ?? config
  const cancelConfigEdit = () => dispatchConfig({ type: 'cancel' })
  const [deadStreams, setDeadStreams] = useState([])
  const [deadStreamsState, setDeadStreamsState] = useState('idle')
  const [loadIssues, setLoadIssues] = useState([])
  const [startChannelsFailed, setStartChannelsFailed] = useState(false)
  const [deadStreamsPagination, setDeadStreamsPagination] = useState({
    page: 1,
    per_page: DEAD_STREAMS_PER_PAGE,
    total_pages: 0,
    has_next: false,
    has_prev: false
  })
  const [totalDeadStreams, setTotalDeadStreams] = useState(0)
  const [startChannels, setStartChannels] = useState([])
  const [queueStartMode, setQueueStartMode] = useState('first')
  const [queueStartChannelId, setQueueStartChannelId] = useState('')
  const [queueStartInitialized, setQueueStartInitialized] = useState(false)
  const { toast } = useToast()

  useEffect(() => {
    const controller = new AbortController()
    loadData(controller.signal)
    loadStartChannels()
    return () => controller.abort()
  }, [])

  const loadData = async (signal) => {
    try {
      if (!signal) refresh()
      const [configResult, hardwareResult] = await Promise.allSettled([
        streamCheckerAPI.getConfig({ signal }), streamCheckerAPI.getHardwareStatus({ signal }),
      ])
      if (signal?.aborted) return
      if (configResult?.status === 'fulfilled') {
        dispatchConfig({ type: 'loaded', config: configResult.value.data })
      }
      if (hardwareResult?.status === 'fulfilled') setHardwareStatus(hardwareResult.value.data)
      if (!queueStartInitialized && configResult?.status === 'fulfilled' && configResult.value.data?.queue) {
        const savedMode = configResult.value.data.queue.start_mode || 'first'
        const savedChannelId = configResult.value.data.queue.start_channel_id
        setQueueStartMode(savedMode)
        if (savedChannelId !== null && savedChannelId !== undefined) {
          setQueueStartChannelId(String(savedChannelId))
        }
        setQueueStartInitialized(true)
      }
      setLoadIssues([
        configResult.status === 'rejected' && 'checker configuration',
        hardwareResult.status === 'rejected' && 'hardware status',
      ].filter(Boolean))
    } catch {
      if (!signal?.aborted) setLoadIssues(['checker configuration', 'hardware status'])
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }

  const loadStartChannels = async () => {
    try {
      const response = await channelsAPI.getChannels({
        sort_by: 'channel_number',
        sort_dir: 'asc',
        per_page: 500
      })
      const channelItems = Array.isArray(response.data)
        ? response.data
        : (response.data?.items || [])
      const usableChannels = channelItems.filter(channel => channel?.id != null)
      setStartChannels(usableChannels)
      if (usableChannels.length > 0) {
        setQueueStartChannelId(current => current || String(usableChannels[0].id))
      }
    } catch {
      setStartChannelsFailed(true)
    }
  }

  const mergeQueueStartConfig = (queueUpdate) => {
    dispatchConfig({ type: 'queueSaved', queue: queueUpdate })
  }

  const persistQueueStart = async (nextMode, nextChannelId = queueStartChannelId) => {
    const selectedChannelId = nextMode === 'channel'
      ? (nextChannelId || startChannels[0]?.id || null)
      : null
    const queueUpdate = {
      start_mode: nextMode,
      start_channel_id: selectedChannelId != null ? Number(selectedChannelId) : null
    }

    setQueueStartMode(nextMode)
    if (nextMode === 'channel' && queueUpdate.start_channel_id != null) {
      setQueueStartChannelId(String(queueUpdate.start_channel_id))
    }
    try {
      setActionLoading('queue-start')
      await streamCheckerAPI.updateConfig({ queue: queueUpdate })
      mergeQueueStartConfig(queueUpdate)
      await loadData()
    } catch (err) {
      setQueueStartMode(queueStartMode)
      setQueueStartChannelId(queueStartChannelId)
      toast({
        title: "Error",
        description: privateText(err.response?.data?.error) || "Failed to save run start",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }


  const handleClearQueue = async () => {
    try {
      setActionLoading('clear-queue')
      await streamCheckerAPI.clearQueue()
      toast({
        title: "Success",
        description: "Queue cleared successfully"
      })
      await loadData()
    } catch (err) {
      toast({
        title: "Error",
        description: "Failed to clear queue",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }

  const handleQueueAllChannels = async () => {
    try {
      setActionLoading('queue-all')
      const payload = { start_mode: queueStartMode }
      if (queueStartMode === 'channel') {
        payload.start_channel_id = queueStartChannelId
      }
      const response = await streamCheckerAPI.queueAllChannels(payload)
      const startName = response.data?.start?.start_channel_name
      toast({
        title: "Success",
        description: startName
          ? `Queued full check starting at ${privateText(startName)}`
          : privateText(response.data?.message) || "Queued full check"
      })
      await loadData()
    } catch (err) {
      toast({
        title: "Error",
        description: privateText(err.response?.data?.error) || "Failed to queue full check",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }

  const handleSaveConfig = async () => {
    try {
      setActionLoading('save-config')
      const { data } = await streamCheckerAPI.updateConfig(editedConfig)
      const savedConfig = data.config ?? editedConfig
      dispatchConfig({ type: 'saved', config: savedConfig })
      toast({
        title: "Success",
        description: "Configuration saved successfully"
      })
      setQueueStartMode(savedConfig.queue?.start_mode || 'first')
      if (savedConfig.queue?.start_channel_id != null) {
        setQueueStartChannelId(String(savedConfig.queue.start_channel_id))
      }
      await loadData()
    } catch (err) {
      toast({
        title: "Error",
        description: privateText(err.response?.data?.error) || "Failed to save configuration",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }

  const updateConfigValue = (path, value) => {
    dispatchConfig({ type: 'change', path, value })
  }

  const loadDeadStreams = async (page = deadStreamsPagination.page) => {
    try {
      setDeadStreamsState('loading')
      const response = await deadStreamsAPI.getDeadStreams({ page, per_page: deadStreamsPagination.per_page })
      const deadStreamsData = response.data.dead_streams || []
      const paginationData = response.data.pagination || {}

      // Validate that backend returned the page we requested
      if (paginationData.page && paginationData.page !== page) {
        toast({
          title: "Warning",
          description: `Requested page ${page} but received page ${paginationData.page}`,
          variant: "default"
        })
      }

      setDeadStreams(deadStreamsData)
      setTotalDeadStreams(response.data.total_dead_streams || 0)
      setDeadStreamsPagination({
        page: paginationData.page || page,
        per_page: paginationData.per_page || deadStreamsPagination.per_page,
        total_pages: paginationData.total_pages || 0,
        has_next: paginationData.has_next || false,
        has_prev: paginationData.has_prev || false
      })
      setDeadStreamsState('ready')
    } catch {
      setDeadStreamsState('failed')
    }
  }

  const handleReviveStream = async (streamUrl) => {
    try {
      setActionLoading(`revive-${streamUrl}`)
      await deadStreamsAPI.reviveStream(streamUrl)
      toast({
        title: "Success",
        description: "Stream marked as alive"
      })
      const page = deadStreamsPagination.page
      await loadDeadStreams(deadStreams.length === 1 && page > 1 ? page - 1 : page)
    } catch (err) {
      toast({
        title: "Error",
        description: privateText(err.response?.data?.error) || "Failed to revive stream",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }

  const handleClearAllDeadStreams = async () => {
    try {
      setActionLoading('clear-all-dead')
      const response = await deadStreamsAPI.clearAllDeadStreams()
      toast({
        title: "Success",
        description: privateText(response.data.message) || "All dead streams cleared"
      })
      await loadDeadStreams(1)
    } catch (err) {
      toast({
        title: "Error",
        description: privateText(err.response?.data?.error) || "Failed to clear dead streams",
        variant: "destructive"
      })
    } finally {
      setActionLoading('')
    }
  }

  if (loading || statusLoading) {
    return (
      <div className="flex h-64 items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
        <Loader2 aria-hidden="true" className="h-6 w-6 animate-spin" />Loading Stream Checker…
      </div>
    )
  }

  const currentProgressDisplay = getCurrentProgressDisplay(status, progress)
  const {
    queueSize,
    inProgress,
    progressStale,
    progressStaleAge,
    isChecking,
    statusLabel,
    staleNoticeTitle,
    staleNoticeText,
    progressRunMode,
    runProfileName,
    runProfileSource,
    qualityProfileName,
    qualityProfileSource,
    capacityProfileName,
    showQualityRules,
    showCurrentProgress,
  } = currentProgressDisplay
  const completed = status?.queue?.completed || 0
  const failed = status?.queue?.failed || 0
  const queued = status?.queue?.queued || 0
  const totalBatch = queued + inProgress + completed + failed
  const batchProgress = totalBatch > 0 ? ((completed + failed) / totalBatch) * 100 : 0
  const providerProgress = progress?.provider_progress || []
  const providerSummary = progress?.provider_summary || {}
  const parallelProgressBadgeText = getParallelProgressBadgeText(status, providerSummary)
  const connectivityGuardFailed = status?.connectivity_guard?.active_failure === true
  const selectedStartChannel = startChannels.find(channel => String(channel.id) === String(queueStartChannelId))
  const firstStartChannel = startChannels[0]
  const lastStartChannel = startChannels[startChannels.length - 1]
  const queueStartLabel = queueStartMode === 'last'
    ? (lastStartChannel?.name || 'Last channel')
    : queueStartMode === 'channel'
      ? (selectedStartChannel?.name || 'Select a channel')
      : (firstStartChannel?.name || 'First channel')
  const queueControlsDisabled = !config || view.unavailable || isChecking || Boolean(actionLoading)
  const queueAllDisabled = queueControlsDisabled || view.paused || (queueStartMode === 'channel' && !queueStartChannelId)
  const unavailable = [...loadIssues, ...(startChannelsFailed ? ['channel list'] : [])]
  const runtimeDeviceLabel = getHardwareRuntimeDeviceLabel(hardwareStatus)
  const ffmpegModeLabel = hardwareStatus?.config?.enabled
    ? (hardwareStatus?.mode_supported ? 'Reported' : 'Not reported')
    : 'Disabled'
  const ffmpegMethodsLabel = Array.isArray(hardwareStatus?.ffmpeg_hwaccels) && hardwareStatus.ffmpeg_hwaccels.length > 0
    ? hardwareStatus.ffmpeg_hwaccels.join(', ')
    : (hardwareStatus?.config?.enabled ? 'No methods reported' : 'Not checked')
  const analysisPathDisplay = getHardwareAnalysisPathDisplay(hardwareStatus)
  const hardwareOperatorNote = getHardwareOperatorNote(hardwareStatus)
  const queueEtaDisplay = getQueueEtaDisplay(status?.queue)
  const externalStaleDisplay = getExternalStaleDiagnosticsDisplay(status?.external_stale_diagnostics)

  return (
    <div className="min-w-0 space-y-4 wrap-anywhere md:space-y-6">
      <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
        <div className="min-w-0">
          <h1 className="text-3xl font-bold tracking-tight">Stream Checker</h1>
          <p className="text-muted-foreground">
            Monitor and manage stream quality checking
          </p>
        </div>
        <div className="flex w-full min-w-0 flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-end xl:w-auto">
          <div className="w-full min-w-0 space-y-1 sm:w-44">
            <Label htmlFor="queue-start-mode" className="text-xs text-muted-foreground">Run Start</Label>
            <Select
              value={queueStartMode}
              onValueChange={(value) => persistQueueStart(value)}
              disabled={queueControlsDisabled}
            >
              <SelectTrigger id="queue-start-mode" className="max-md:min-h-11">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className={checkerMenu}>
                <SelectItem value="first">First channel</SelectItem>
                <SelectItem value="last">Last channel</SelectItem>
                <SelectItem value="channel" disabled={!startChannels.length}>Selected channel</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {queueStartMode === 'channel' && (
            <div className="w-full min-w-0 space-y-1 sm:w-64">
              <Label htmlFor="queue-start-channel" className="text-xs text-muted-foreground">Channel</Label>
              <Select
                value={queueStartChannelId}
                onValueChange={(value) => persistQueueStart('channel', value)}
                disabled={queueControlsDisabled || startChannels.length === 0}
              >
                <SelectTrigger id="queue-start-channel" className="max-md:min-h-11">
                  <SelectValue placeholder="Select channel" />
                </SelectTrigger>
                <SelectContent className={checkerMenu}>
                  {startChannels.map(channel => (
                    <SelectItem key={channel.id} value={String(channel.id)}>
                      {privateText(channel.name) || `Channel ${channel.id}`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          <Button
            type="button"
            variant="outline"
            onClick={() => persistQueueStart(queueStartMode, queueStartChannelId)}
            disabled={queueControlsDisabled || (queueStartMode === 'channel' && !queueStartChannelId)}
            className="w-full gap-2 max-md:min-h-11 sm:w-auto"
          >
            {actionLoading === 'queue-start' ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Save className="h-4 w-4" />
            )}
            Save Start
          </Button>
          <Button
            onClick={handleQueueAllChannels}
            disabled={queueAllDisabled}
            className="w-full max-md:min-h-11 sm:w-auto sm:min-w-44"
          >
            {actionLoading === 'queue-all' ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <PlayCircle className="mr-2 h-4 w-4" />
            )}
            Check All
          </Button>
        </div>
      </div>
      {config && <div className="text-sm text-muted-foreground" role="status">
        Next run starts at <span className="font-medium text-foreground">{privateText(queueStartLabel)}</span>
        {actionLoading === 'queue-start' && <span className="ml-2">Saving…</span>}
      </div>}
      {unavailable.length > 0 && <Alert variant="destructive">
        <AlertCircle aria-hidden="true" className="size-4" />
        <AlertTitle>Some checker data is unavailable</AlertTitle>
        <AlertDescription>Could not load {unavailable.join(', ')}. Reload this page to try again.</AlertDescription>
      </Alert>}

      {/* Status Overview */}
      <div className="grid grid-cols-2 gap-2 md:gap-4 lg:grid-cols-4 max-md:[&>div>div]:px-3 max-md:[&>div>div]:pb-3 max-md:[&>div>div:first-child]:pt-3">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Status</CardTitle>
            <Activity className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="flex items-center gap-2">
              <Badge variant={isChecking ? "default" : "secondary"}>
                {view.unavailable ? 'Unavailable' : statusLabel}
              </Badge>
            </div>
            <p className="text-xs text-muted-foreground mt-2">
              Mode: {status?.parallel?.mode || 'sequential'}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Queue Size</CardTitle>
            <List className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{queueSize}</div>
            <p className="text-xs text-muted-foreground">
              {inProgress > 0 ? `${inProgress} in progress` : 'No channels processing'}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Completed</CardTitle>
            <CheckCircle2 className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{completed}</div>
            <p className="text-xs text-muted-foreground">
              Channels checked this session
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Failed</CardTitle>
            <AlertCircle className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{failed}</div>
            <p className="text-xs text-muted-foreground">
              Channels with errors
            </p>
          </CardContent>
        </Card>
      </div>

      {connectivityGuardFailed && (
        <Alert variant="destructive">
          <ShieldAlert className="h-4 w-4" />
          <AlertTitle>Connectivity Check Failed</AlertTitle>
          <AlertDescription>
            <NetworkText>{status?.connectivity_guard?.message || 'Quality checking was stopped before channel streams were changed.'}</NetworkText>
          </AlertDescription>
        </Alert>
      )}

      {progressStale && (
        <div
          className="min-w-0 w-full overflow-hidden rounded-md border border-border bg-muted/30 px-4 py-3 text-sm text-muted-foreground"
          style={{ maxWidth: 'min(100%, calc(100vw - 3rem))' }}
        >
          <div className="flex min-w-0 items-start gap-2">
            <Info className="mt-0.5 h-4 w-4 flex-none text-muted-foreground" />
            <div className="min-w-0 space-y-1">
              <p className="min-w-0 max-w-full wrap-break-word font-medium text-foreground">{staleNoticeTitle}</p>
              <p className="min-w-0 max-w-full whitespace-normal wrap-anywhere">
                {staleNoticeText}
                {Number.isFinite(Number(progressStaleAge)) && (
                  <span className="ml-1">Last update age: {formatDuration(Number(progressStaleAge))}.</span>
                )}
              </p>
            </div>
          </div>
        </div>
      )}

      {externalStaleDisplay && (
        <div
          className="min-w-0 w-fit max-w-full overflow-hidden rounded-md border border-border/60 bg-transparent px-3 py-2 text-xs text-muted-foreground"
          style={{ maxWidth: 'min(100%, calc(100vw - 3rem))' }}
        >
          <div className="flex min-w-0 items-start gap-2">
            <Info className="mt-0.5 h-3.5 w-3.5 flex-none text-muted-foreground" />
            <div className="min-w-0 space-y-1">
              <p className="min-w-0 max-w-full whitespace-normal wrap-anywhere">
                <span className="font-medium text-foreground">{externalStaleDisplay.title}.</span>{' '}
                {externalStaleDisplay.text}
              </p>
              {externalStaleDisplay.detail && (
                <p className="min-w-0 max-w-full whitespace-normal text-xs wrap-anywhere">{externalStaleDisplay.detail}</p>
              )}
              {externalStaleDisplay.accounts.length > 0 && (
                <p className="min-w-0 max-w-full whitespace-normal text-xs wrap-anywhere">
                  <NetworkText>{externalStaleDisplay.accounts.join(' | ')}</NetworkText>
                </p>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Batch Progress — hidden during single channel checks to avoid showing
           stale counters from the previous automation run */}
      {isChecking && totalBatch > 0 && !progress?.is_single_channel_check && (
        <Card>
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle>Batch Progress</CardTitle>
              {queueEtaDisplay.label ? (
                <span
                  className={`text-sm text-muted-foreground font-medium bg-secondary/50 px-2 py-1 rounded-md ${queueEtaDisplay.pulse ? 'animate-pulse text-primary/70' : ''}`}
                  title={privateText(queueEtaDisplay.title)}
                >
                  {queueEtaDisplay.label}
                </span>
              ) : (
                null
              )}
            </div>
            <CardDescription>Checking {totalBatch} channels</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-2">
              <div className="flex justify-between text-sm">
                <span className="text-muted-foreground">{completed + failed} of {totalBatch} channels processed</span>
                <span className="font-medium">{Math.round(batchProgress)}%</span>
              </div>
              <Progress aria-label="Batch progress" aria-valuenow={Math.round(batchProgress)} value={batchProgress} className="h-2" />
            </div>
          </CardContent>
        </Card>
      )}

      {/* Current Progress */}
      {parallelChecks.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Running Game Checks</CardTitle>
            <CardDescription>
              {parallelChecks.length} game checks share the global worker and provider connection limits.
              Select a game to view its progress below.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            {parallelChecks.map(run => (
              <Button
                key={`${run.channel_id}:${run.queue_entry_token}`}
                variant={String(progress?.channel_id) === String(run.channel_id) ? 'default' : 'outline'}
                onClick={() => setSelectedCheckChannel(String(run.channel_id))}
                aria-pressed={String(progress?.channel_id) === String(run.channel_id)}
                className="h-auto min-h-11 w-full min-w-0 max-w-full flex-col items-start gap-1 whitespace-normal py-2 text-left sm:w-auto"
              >
                <span>{privateText(run.progress?.channel_name) || `Channel ${run.channel_id}`}</span>
                <span className="text-xs font-normal">{privateText(run.progress?.step) || 'Starting'} · {run.progress?.percentage || 0}%</span>
              </Button>
            ))}
          </CardContent>
        </Card>
      )}
      {showCurrentProgress && (
        <Card>
          <CardHeader className="max-md:p-3">
            <CardTitle>Current Progress</CardTitle>
            <CardDescription>
              <NetworkText>{progress.channel_name || 'Processing…'}</NetworkText>
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 max-md:p-3 max-md:pt-0">
            <div className="space-y-2">
              <div className="flex justify-between gap-2 text-sm">
                <span className="text-muted-foreground"><NetworkText>{progress.step || 'Checking'}</NetworkText></span>
                <span className="shrink-0 font-medium">{progress.percentage || 0}%</span>
              </div>
              <Progress aria-label="Current channel progress" aria-valuenow={progress.percentage || 0}
                value={progress.percentage || 0} className="h-2" />
              <p className="text-xs text-muted-foreground"><NetworkText>{progress.step_detail}</NetworkText></p>
            </div>

            <div className="flex flex-wrap items-center gap-2 text-sm pb-2 border-b">
              <Badge variant="outline">{progress.status}</Badge>
              {progressRunMode && (
                <Badge variant="secondary">
                  Run Mode: {progressRunMode}
                </Badge>
              )}
              {runProfileName && (
                <Badge variant={runProfileSource === 'forced' ? 'default' : 'outline'}>
                  Run Profile: {privateText(runProfileName)}
                </Badge>
              )}
              {showQualityRules && (
                <Badge variant={qualityProfileSource === 'forced' ? 'default' : 'outline'}>
                  Quality Rules: {privateText(qualityProfileName)}
                </Badge>
              )}
              {capacityProfileName && (
                <Badge variant="outline">
                  Capacity Profile: {privateText(capacityProfileName)}
                </Badge>
              )}
              {parallelProgressBadgeText && (
                <Badge variant="secondary">
                  {parallelProgressBadgeText}
                </Badge>
              )}
            </div>

            <ProviderProgress key={progress.channel_id} providers={providerProgress} summary={providerSummary} compact={compact} />
            <StreamProgress progress={progress} workerCount={status?.parallel?.max_workers} compact={compact} />
          </CardContent>
        </Card>
      )}

      {/* Queue Information */}
      {queueSize > 0 && (
        <Card>
          <CardHeader className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div>
              <CardTitle>Stream Queue</CardTitle>
              <CardDescription>
                {queueSize} channels waiting to be checked
              </CardDescription>
            </div>
            <ConfirmClear label="Clear Queue" title="Clear the stream queue?" busy={actionLoading === 'clear-queue'}
              disabled={Boolean(actionLoading) || view.unavailable} onConfirm={handleClearQueue}>
              This removes all waiting channels and requests a stop for checks currently running in the queue.
            </ConfirmClear>
          </CardHeader>
        </Card>
      )}

      <Separator />

      {/* Configuration Section */}
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0">
            <CardTitle id="checker-configuration" tabIndex={-1}>Stream Checker Configuration</CardTitle>
            <CardDescription>
              Configure stream analysis and checking parameters
            </CardDescription>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={configEditing ? cancelConfigEdit : () => dispatchConfig({ type: 'edit' })}
            disabled={!config || actionLoading === 'save-config'}
            className="self-start max-md:min-h-11 sm:shrink-0"
          >
            <Settings className="mr-2 h-4 w-4" />
            {configEditing ? 'Cancel' : 'Edit'}
          </Button>
        </CardHeader>
        <CardContent className="space-y-6 max-md:px-3 max-md:[&_button[role=combobox]]:min-h-11 max-md:[&_button[role=tab]]:min-h-11 max-md:[&_input]:min-h-11">
          {config && (
            <>
              <SettingsView view={settingsView} disabled={actionLoading === 'save-config'}>
                Start with a 30-second sample. Keep the connectivity guard on to avoid acting on a network outage.
              </SettingsView>
              <div className="space-y-2" hidden={settingsView.basic}>
                <Label>Pipeline Mode</Label>
                <div className="text-sm bg-muted p-3 rounded-md">
                  <span className="font-medium">{config.pipeline_mode}</span>
                  <p className="text-xs text-muted-foreground mt-1">
                    Pipeline mode is managed in Automation Settings
                  </p>
                </div>
              </div>

              {/* Tabs for Configuration Sections */}
              <Tabs key={target} defaultValue={linkedTab || "analysis"} className="w-full">
                <TabsList aria-label="Stream checker configuration" className="grid h-auto min-h-10 w-full grid-cols-1 gap-1 sm:grid-cols-2 lg:grid-cols-5 [&>button]:whitespace-normal">
                  <TabsTrigger value="analysis">Stream Analysis</TabsTrigger>
                  <TabsTrigger value="queue">Queue</TabsTrigger>
                  <TabsTrigger value="concurrent">Concurrent Checking</TabsTrigger>
                  <TabsTrigger value="safety">Safety</TabsTrigger>
                  <TabsTrigger value="dead-streams">Dead Streams</TabsTrigger>
                </TabsList>

                {/* Stream Analysis Tab */}
                <TabsContent value="analysis" className="mt-4 space-y-4">
                  <div className="grid gap-4 md:grid-cols-2">
                    <div className="space-y-2">
                      <Label htmlFor="ffmpeg_duration">FFmpeg Duration (seconds)</Label>
                      <Input
                        id="ffmpeg_duration"
                        type="number"
                        value={editedConfig?.stream_analysis?.ffmpeg_duration || 30}
                        onChange={(e) => updateConfigValue('stream_analysis.ffmpeg_duration', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={5}
                        max={120}
                      />
                      <p className="text-xs text-muted-foreground">
                        Basis analysis duration (5-120 seconds). Blank/freeze profiles use a separate visual probe that is automatically extended to at least the detector threshold plus 1 second; Changelog shows its effective duration and completion state.
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="timeout">Timeout (seconds)</Label>
                      <Input
                        id="timeout"
                        type="number"
                        value={editedConfig?.stream_analysis?.timeout || 30}
                        onChange={(e) => updateConfigValue('stream_analysis.timeout', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={10}
                        max={300}
                      />
                      <p className="text-xs text-muted-foreground">
                        Base timeout for stream operations (does not include duration or startup buffer)
                      </p>
                    </div>

                    <div className="space-y-2" hidden={settingsView.basic}>
                      <Label htmlFor="stream_startup_buffer">Stream Startup Buffer (seconds)</Label>
                      <Input
                        id="stream_startup_buffer"
                        type="number"
                        value={editedConfig?.stream_analysis?.stream_startup_buffer || 10}
                        onChange={(e) => updateConfigValue('stream_analysis.stream_startup_buffer', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={5}
                        max={120}
                      />
                      <p className="text-xs text-muted-foreground">
                        Maximum time to wait for stream to start (actual timeout = timeout + duration + buffer)
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="retries">Retry Attempts</Label>
                      <Input
                        id="retries"
                        type="number"
                        value={editedConfig?.stream_analysis?.retries ?? 1}
                        onChange={(e) => updateConfigValue('stream_analysis.retries', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={0}
                        max={5}
                      />
                      <p className="text-xs text-muted-foreground">
                        Number of retry attempts for failed streams
                      </p>
                    </div>

                    <div className="space-y-2" hidden={settingsView.basic}>
                      <Label htmlFor="retry_delay">Retry Delay (seconds)</Label>
                      <Input
                        id="retry_delay"
                        type="number"
                        value={editedConfig?.stream_analysis?.retry_delay || 10}
                        onChange={(e) => updateConfigValue('stream_analysis.retry_delay', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={1}
                        max={60}
                      />
                      <p className="text-xs text-muted-foreground">
                        Delay between retry attempts
                      </p>
                    </div>

                    <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
                      <div className="space-y-0.5">
                        <Label htmlFor="bitrate_recheck_enabled">Bitrate Recheck</Label>
                        <p className="text-xs text-muted-foreground">
                          Recheck missing bitrate serially after initial probes
                        </p>
                      </div>
                      <Switch className={touchSwitch}
                        id="bitrate_recheck_enabled"
                        checked={editedConfig?.stream_analysis?.bitrate_recheck_enabled !== false}
                        onCheckedChange={(checked) => updateConfigValue('stream_analysis.bitrate_recheck_enabled', checked)}
                        disabled={!configEditing}
                      />
                    </div>

                    <div className="space-y-2" hidden={settingsView.basic}>
                      <Label htmlFor="max_loop_duration">Loop Probe Duration (seconds)</Label>
                      <Input
                        id="max_loop_duration"
                        type="number"
                        value={editedConfig?.stream_analysis?.max_loop_duration || 120}
                        onChange={(e) => updateConfigValue('stream_analysis.max_loop_duration', Math.min(240, Math.max(20, parseInt(e.target.value) || 120)))}
                        disabled={!configEditing}
                        min={20}
                        max={240}
                      />
                      <p className="text-xs text-muted-foreground">
                        Maximum loop period to detect — probes each stream for 3× this value (20–240 seconds)
                      </p>
                    </div>

                    <div className="space-y-2 md:col-span-2" hidden={settingsView.basic}>
                      <Label htmlFor="user_agent">FFmpeg/FFprobe User Agent</Label>
                      <Input
                        id="user_agent"
                        type="text"
                        value={editedConfig?.stream_analysis?.user_agent || 'VLC/3.0.14'}
                        onChange={(e) => updateConfigValue('stream_analysis.user_agent', e.target.value)}
                        disabled={!configEditing}
                        maxLength={200}
                      />
                      <p className="text-xs text-muted-foreground">
                        User agent string for ffmpeg/ffprobe (for strict stream providers)
                      </p>
                    </div>

                    <div className="space-y-4 rounded-md border border-border p-4 md:col-span-2">
                      <div className="flex items-center justify-between gap-4">
                        <div className="space-y-0.5">
                          <Label htmlFor="hardware_acceleration_enabled">Hardware Acceleration</Label>
                          <p className="text-xs text-muted-foreground">
                            Accelerate video decoding for visual checks. Bitrate checks copy video packets.
                          </p>
                        </div>
                        <Switch className={touchSwitch}
                          id="hardware_acceleration_enabled"
                          checked={editedConfig?.stream_analysis?.hardware_acceleration?.enabled === true}
                          onCheckedChange={(checked) => updateConfigValue('stream_analysis.hardware_acceleration.enabled', checked)}
                          disabled={!configEditing}
                        />
                      </div>

                      <div className="grid gap-4 md:grid-cols-3" hidden={settingsView.basic}>
                        <div className="space-y-2">
                          <Label htmlFor="hardware_acceleration_mode">Mode</Label>
                          <Select
                            value={editedConfig?.stream_analysis?.hardware_acceleration?.mode || 'auto'}
                            onValueChange={(value) => updateConfigValue('stream_analysis.hardware_acceleration.mode', value)}
                            disabled={!configEditing || editedConfig?.stream_analysis?.hardware_acceleration?.enabled !== true}
                          >
                            <SelectTrigger id="hardware_acceleration_mode">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent className={checkerMenu}>
                              <SelectItem value="auto">Auto</SelectItem>
                              <SelectItem value="cuda">CUDA</SelectItem>
                              <SelectItem value="vaapi">VAAPI</SelectItem>
                              <SelectItem value="qsv">QSV</SelectItem>
                              <SelectItem value="d3d11va">D3D11VA</SelectItem>
                              <SelectItem value="dxva2">DXVA2</SelectItem>
                              <SelectItem value="vdpau">VDPAU</SelectItem>
                              <SelectItem value="videotoolbox">VideoToolbox</SelectItem>
                            </SelectContent>
                          </Select>
                          <p className="text-xs text-muted-foreground">
                            Auto resolves DRI devices to VAAPI; use QSV only after a probe proves it initializes on this host
                          </p>
                        </div>

                        <div className="space-y-2">
                          <Label htmlFor="hardware_acceleration_device">Device</Label>
                          <Input
                            id="hardware_acceleration_device"
                            type="text"
                            value={editedConfig?.stream_analysis?.hardware_acceleration?.device || ''}
                            onChange={(e) => updateConfigValue('stream_analysis.hardware_acceleration.device', e.target.value)}
                            disabled={!configEditing || editedConfig?.stream_analysis?.hardware_acceleration?.enabled !== true}
                            maxLength={200}
                            placeholder="Default"
                          />
                          <p className="text-xs text-muted-foreground">
                            Optional ffmpeg device path or index
                          </p>
                          <p className="text-xs text-muted-foreground">
                            Runtime device: {runtimeDeviceLabel}
                          </p>
                        </div>

                        <div className="flex items-center justify-between gap-4 rounded-md border border-border px-3 py-2">
                          <div className="space-y-0.5">
                            <Label htmlFor="hardware_acceleration_fallback">CPU Fallback</Label>
                            <p className="text-xs text-muted-foreground">
                              Retry on CPU if hardware decoding fails to initialize or times out
                            </p>
                          </div>
                          <Switch className={touchSwitch}
                            id="hardware_acceleration_fallback"
                            checked={editedConfig?.stream_analysis?.hardware_acceleration?.allow_fallback !== false}
                            onCheckedChange={(checked) => updateConfigValue('stream_analysis.hardware_acceleration.allow_fallback', checked)}
                            disabled={!configEditing || editedConfig?.stream_analysis?.hardware_acceleration?.enabled !== true}
                          />
                        </div>
                      </div>

                      <div className="grid gap-3 text-xs md:grid-cols-4">
                        <div className="rounded-md border border-border px-3 py-2">
                          <div className="text-muted-foreground">Runtime Device</div>
                          <div className="mt-1 font-medium text-foreground">{runtimeDeviceLabel}</div>
                        </div>
                        <div className="rounded-md border border-border px-3 py-2">
                          <div className="text-muted-foreground">Selected Mode</div>
                          <div className="mt-1 flex flex-wrap items-center gap-2">
                            <span className="font-medium text-foreground">
                              {hardwareStatus?.config?.mode || 'auto'}
                            </span>
                            <Badge variant={hardwareStatus?.mode_supported ? 'default' : 'secondary'}>
                              {ffmpegModeLabel}
                            </Badge>
                          </div>
                        </div>
                        <div className="rounded-md border border-border px-3 py-2">
                          <div className="text-muted-foreground">FFmpeg Reported Methods</div>
                          <div className="mt-1 font-medium text-foreground">{ffmpegMethodsLabel}</div>
                        </div>
                        <div className="rounded-md border border-border px-3 py-2">
                          <div className="text-muted-foreground">Analysis Path</div>
                          <div className="mt-1 flex flex-col gap-1">
                            <Badge variant={analysisPathDisplay.variant} className="w-fit">
                              {analysisPathDisplay.label}
                            </Badge>
                            <div className="text-muted-foreground">
                              {analysisPathDisplay.description}
                            </div>
                          </div>
                        </div>
                      </div>

                      <Alert variant={hardwareOperatorNote.variant === 'destructive' ? 'destructive' : undefined}>
                        {hardwareOperatorNote.variant === 'destructive' ? (
                          <ShieldAlert className="h-4 w-4" />
                        ) : (
                          <ShieldCheck className="h-4 w-4" />
                        )}
                        <AlertTitle>{hardwareOperatorNote.title}</AlertTitle>
                        <AlertDescription>
                          {hardwareOperatorNote.description}
                        </AlertDescription>
                      </Alert>
                    </div>
                  </div>
                </TabsContent>

                {/* Queue Tab */}
                <TabsContent value="queue" className="mt-4 space-y-4">
                  <Alert>
                    <List className="h-4 w-4" />
                    <AlertTitle>Priority Queue</AlertTitle>
                    <AlertDescription>
                      Higher-priority waiting channels run before lower-priority work, while the channel already being checked is allowed to finish. Event checks use the same queue and continue after the current channel.
                    </AlertDescription>
                  </Alert>

                  <div className="grid gap-4 md:grid-cols-2">
                    <div className="space-y-2">
                      <Label htmlFor="default_queue_start_mode">Default Run Start</Label>
                      <Select
                        value={editedConfig?.queue?.start_mode || 'first'}
                        onValueChange={(value) => {
                          updateConfigValue('queue.start_mode', value)
                          if (value === 'channel' && !editedConfig?.queue?.start_channel_id && startChannels[0]) {
                            updateConfigValue('queue.start_channel_id', startChannels[0].id)
                          }
                        }}
                        disabled={!configEditing}
                      >
                        <SelectTrigger id="default_queue_start_mode">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent className={checkerMenu}>
                          <SelectItem value="first">First channel</SelectItem>
                          <SelectItem value="last">Last channel</SelectItem>
                          <SelectItem value="channel" disabled={!startChannels.length}>Selected channel</SelectItem>
                        </SelectContent>
                      </Select>
                      <p className="text-xs text-muted-foreground">
                        Default start point for manual quality-check runs when no per-run choice is supplied
                      </p>
                    </div>

                    {editedConfig?.queue?.start_mode === 'channel' && (
                      <div className="space-y-2">
                        <Label htmlFor="default_queue_start_channel">Default Start Channel</Label>
                        <Select
                          value={editedConfig?.queue?.start_channel_id != null ? String(editedConfig.queue.start_channel_id) : ''}
                          onValueChange={(value) => updateConfigValue('queue.start_channel_id', parseInt(value))}
                          disabled={!configEditing || startChannels.length === 0}
                        >
                          <SelectTrigger id="default_queue_start_channel">
                            <SelectValue placeholder="Select channel" />
                          </SelectTrigger>
                          <SelectContent className={checkerMenu}>
                            {startChannels.map(channel => (
                              <SelectItem key={channel.id} value={String(channel.id)}>
                                {privateText(channel.name) || `Channel ${channel.id}`}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                        <p className="text-xs text-muted-foreground">
                          The queue rotates to this channel, then continues through the remaining channel order
                        </p>
                      </div>
                    )}

                    <div className="space-y-2">
                      <Label htmlFor="max_channels_per_run">Max Channels Per Run</Label>
                      <Input
                        id="max_channels_per_run"
                        type="number"
                        value={editedConfig?.queue?.max_channels_per_run || 50}
                        onChange={(e) => updateConfigValue('queue.max_channels_per_run', parseInt(e.target.value))}
                        disabled={!configEditing}
                        min={1}
                        max={1000}
                      />
                    </div>
                  </div>
                </TabsContent>

                {/* Concurrent Checking Tab */}
                <TabsContent value="concurrent" className="mt-4 space-y-4">
                  <Alert>
                    <Activity className="h-4 w-4" />
                    <AlertTitle>Check Capacity</AlertTitle>
                    <AlertDescription>
                      `Check slots full` means the checker is waiting for global workers, provider/profile slots, or viewer-protected capacity. Distinct usable profiles are independent provider credentials: finite route limits add to the account aggregate, while profiles with the same credential target (including default aliases) share capacity. M3U account Max Streams is only the no-active-profile fallback; active profiles without a usable route fail closed. Each probe URL is bound to its exact reserved profile; non-default profiles must produce their own valid credential rewrite. The Profile Matrix is read-only status/API information, not an editor. Viewer-preempted probes are skipped safely and can be checked again later.
                    </AlertDescription>
                  </Alert>

                  <div className="flex items-center justify-between">
                    <div className="space-y-0.5">
                      <Label htmlFor="concurrent_enabled">Enable Concurrent Checking</Label>
                      <p className="text-xs text-muted-foreground">
                        Check multiple streams in parallel for faster processing
                      </p>
                    </div>
                    <Switch className={touchSwitch}
                      id="concurrent_enabled"
                      checked={editedConfig?.concurrent_streams?.enabled !== false}
                      onCheckedChange={(checked) => updateConfigValue('concurrent_streams.enabled', checked)}
                      disabled={!configEditing}
                    />
                  </div>

                  <div className="space-y-2">
                    <Label htmlFor="global_limit">Global Concurrent Limit</Label>
                    <Input
                      id="global_limit"
                      type="number"
                      value={editedConfig?.concurrent_streams?.global_limit || 10}
                      onChange={(e) => updateConfigValue('concurrent_streams.global_limit', parseInt(e.target.value))}
                      disabled={!configEditing || !editedConfig?.concurrent_streams?.enabled}
                      min={1}
                      max={50}
                    />
                    <p className="text-xs text-muted-foreground">
                      Maximum number of streams to check simultaneously (1-50)
                    </p>
                  </div>

                  <div className="space-y-2" hidden={settingsView.basic}>
                    <Label htmlFor="stagger_delay">Stagger Delay (seconds)</Label>
                    <Input
                      id="stagger_delay"
                      type="number"
                      step="0.1"
                      value={editedConfig?.concurrent_streams?.stagger_delay ?? 1.0}
                      onChange={(e) => updateConfigValue('concurrent_streams.stagger_delay', parseFloat(e.target.value))}
                      disabled={!configEditing || !editedConfig?.concurrent_streams?.enabled}
                      min={0}
                      max={10}
                    />
                    <p className="text-xs text-muted-foreground">
                      Delay between starting each concurrent check to prevent overload
                    </p>
                  </div>

                  <div className="space-y-2" hidden={settingsView.basic}>
                    <Label htmlFor="provider_wait_timeout">Provider Wait Timeout (seconds)</Label>
                    <Input
                      id="provider_wait_timeout"
                      type="number"
                      value={editedConfig?.concurrent_streams?.provider_wait_timeout ?? 180}
                      onChange={(e) => updateConfigValue('concurrent_streams.provider_wait_timeout', parseInt(e.target.value))}
                      disabled={!configEditing || !editedConfig?.concurrent_streams?.enabled}
                      min={30}
                      max={900}
                    />
                    <p className="text-xs text-muted-foreground">
                      Maximum wait when provider capacity is held by active viewers before preserving existing stream state
                    </p>
                  </div>
                </TabsContent>


                {/* Safety Tab */}
                <TabsContent value="safety" className="mt-4 space-y-4">
                  <div className="flex items-center justify-between">
                    <div className="space-y-0.5">
                      <Label htmlFor="connectivity_guard_enabled">Connectivity Guard</Label>
                      <p className="text-xs text-muted-foreground">
                        Verify internet and Dispatcharr API reachability before stream checks can mark streams dead or update channel assignments
                      </p>
                    </div>
                    <Switch className={touchSwitch}
                      id="connectivity_guard_enabled"
                      checked={editedConfig?.connectivity_guard?.enabled !== false}
                      onCheckedChange={(checked) => updateConfigValue('connectivity_guard.enabled', checked)}
                      disabled={!configEditing}
                    />
                  </div>

                  <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4" hidden={settingsView.basic}>
                    <div className="space-y-2">
                      <Label htmlFor="connectivity_guard_timeout">Connectivity Timeout (seconds)</Label>
                      <Input
                        id="connectivity_guard_timeout"
                        type="number"
                        step="0.5"
                        value={editedConfig?.connectivity_guard?.timeout_seconds ?? 3}
                        onChange={(e) => updateConfigValue('connectivity_guard.timeout_seconds', parseFloat(e.target.value))}
                        disabled={!configEditing || editedConfig?.connectivity_guard?.enabled === false}
                        min={1}
                        max={15}
                      />
                      <p className="text-xs text-muted-foreground">
                        Per-attempt probe timeout
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="connectivity_guard_retries">Connectivity Retries</Label>
                      <Input
                        id="connectivity_guard_retries"
                        type="number"
                        value={editedConfig?.connectivity_guard?.retry_attempts ?? 2}
                        onChange={(e) => updateConfigValue('connectivity_guard.retry_attempts', parseInt(e.target.value))}
                        disabled={!configEditing || editedConfig?.connectivity_guard?.enabled === false}
                        min={0}
                        max={10}
                      />
                      <p className="text-xs text-muted-foreground">
                        Extra attempts before fail-closed abort
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="connectivity_guard_retry_backoff">Retry Backoff (seconds)</Label>
                      <Input
                        id="connectivity_guard_retry_backoff"
                        type="number"
                        step="0.5"
                        value={editedConfig?.connectivity_guard?.retry_backoff_seconds ?? 1}
                        onChange={(e) => updateConfigValue('connectivity_guard.retry_backoff_seconds', parseFloat(e.target.value))}
                        disabled={!configEditing || editedConfig?.connectivity_guard?.enabled === false}
                        min={0}
                        max={30}
                      />
                      <p className="text-xs text-muted-foreground">
                        Pause between transient retry attempts
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="connectivity_guard_stale_recheck">Recovery Recheck (seconds)</Label>
                      <Input
                        id="connectivity_guard_stale_recheck"
                        type="number"
                        value={editedConfig?.connectivity_guard?.stale_recheck_interval_seconds ?? 60}
                        onChange={(e) => updateConfigValue('connectivity_guard.stale_recheck_interval_seconds', parseInt(e.target.value))}
                        disabled={!configEditing || editedConfig?.connectivity_guard?.enabled === false}
                        min={10}
                        max={3600}
                      />
                      <p className="text-xs text-muted-foreground">
                        How often an idle stale failure is rechecked
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 rounded-md border p-3 text-sm">
                    {editedConfig?.connectivity_guard?.enabled === false ? (
                      <ShieldAlert className="h-4 w-4 text-muted-foreground" />
                    ) : (
                      <ShieldCheck className="h-4 w-4 text-muted-foreground" />
                    )}
                    <span>
                      {editedConfig?.connectivity_guard?.enabled === false
                        ? 'Connectivity guard disabled'
                        : 'Connectivity guard enabled'}
                    </span>
                  </div>

                </TabsContent>

                {/* Dead Streams Tab */}
                <TabsContent value="dead-streams" className="mt-4">
                  <DeadStreamsPanel streams={deadStreams} state={deadStreamsState} total={totalDeadStreams}
                    compact={compact} pagination={deadStreamsPagination} actionLoading={actionLoading}
                    onLoad={loadDeadStreams} onClear={handleClearAllDeadStreams} onRevive={handleReviveStream} />
                </TabsContent>
              </Tabs>

              {configEditing && (
                <div className="flex flex-col gap-2 pt-4 sm:flex-row sm:justify-end max-md:[&_button]:min-h-11">
                  <Button
                    variant="outline"
                    onClick={cancelConfigEdit}
                    disabled={actionLoading === 'save-config'}
                  >
                    Cancel
                  </Button>
                  <Button
                    onClick={handleSaveConfig}
                    disabled={Boolean(actionLoading)}
                  >
                    {actionLoading === 'save-config' ? (
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    ) : null}
                    Save Configuration
                  </Button>
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
