import { useState, useEffect } from 'react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog.jsx'
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { useToast } from '@/hooks/use-toast.js'
import { automationAPI } from '@/services/api.js'
import { AlertTriangle, Plus, Trash2, Edit2, Clock, Calendar, Loader2 } from 'lucide-react'
import { useSettingTarget } from '@/hooks/use-setting-target.js'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'

const formatSchedule = (schedule) => {
  if (!schedule) return 'Not configured'
  if (schedule.type === 'interval') {
    return `Every ${schedule.value} minutes`
  } else if (schedule.type === 'cron') {
    return `Cron: ${schedule.value}`
  }
  return 'Unknown'
}

const formatSkipTime = (value) => {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return ''
  return parsed.toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  })
}

const formatLastSkip = (skip) => {
  if (!skip) return ''
  const time = formatSkipTime(skip.skipped_at)
  const reason = skip.message || 'Automatic run skipped'
  return time ? `${reason} (${time})` : reason
}

function PeriodStatus({ period }) {
  if (period.enabled === false) return <Badge variant="secondary">Disabled</Badge>
  if (!period.channel_count) return <Badge variant="outline">No assigned channels</Badge>
  return <Badge className="bg-green-700 text-white">Enabled</Badge>
}

export function PeriodCard({ period, edit, remove }) {
  return <ResultCard title={period.name} status={<PeriodStatus period={period} />}
    reason={<>
      <p>{formatSchedule(period.schedule)} · {period.channel_count || 0} channel{period.channel_count !== 1 ? 's' : ''}</p>
      {period.last_skip && <p className="mt-1 text-amber-800 dark:text-amber-300">Last skip · {formatLastSkip(period.last_skip)}</p>}
    </>}
    actions={<>
      <Button size="sm" aria-label={'Edit ' + period.name} onClick={() => edit(period)}>Edit</Button>
      <Button size="sm" variant="outline" className="text-destructive" aria-label={'Delete ' + period.name}
        onClick={() => remove(period)}>Delete</Button>
    </>}>
    <p>Period #{period.id} · Priority {period.priority || 0}</p>
    <p>Startup catch-up {period.catch_up_missed_runs ? 'on' : 'off'}</p>
    <p>Missed-run grace {Number(period.missed_run_grace_minutes) > 0 ? period.missed_run_grace_minutes + ' min' : 'off'}</p>
  </ResultCard>
}

export default function AutomationPeriods({ destination = {} }) {
  const compact = useCompactView()
  const [failed, setFailed] = useState(false)
  const [periods, setPeriods] = useState([])
  const [dialogError, setDialogError] = useState('')
  const [loading, setLoading] = useState(true)
  const [editDialogOpen, setEditDialogOpen] = useState(false)
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [currentPeriod, setCurrentPeriod] = useState(null)
  const [periodToDelete, setPeriodToDelete] = useState(null)
  const [saving, setSaving] = useState(false)

  const { toast } = useToast()
  useSettingTarget(destination.pick, editDialogOpen)
  useSettingTarget(destination.pick && 'choose-period', !loading && !editDialogOpen)

  useEffect(() => {
    loadData()
  }, [])

  const loadData = async () => {
    try {
      setLoading(true)
      setFailed(false)
      const periodsResponse = await automationAPI.getPeriods()
      setPeriods(periodsResponse.data)
    } catch (err) {
      setFailed(true)
      console.error('Failed to load automation periods:', err)
      toast({
        title: "Error",
        description: "Failed to load automation periods",
        variant: "destructive"
      })
    } finally {
      setLoading(false)
    }
  }

  const handleCreate = () => {
    setDialogError('')
    setCurrentPeriod({
      name: '',
      schedule: { type: 'interval', value: 60 },
      priority: 0,
      catch_up_missed_runs: false,
      missed_run_grace_minutes: 0
    })
    setEditDialogOpen(true)
  }

  const handleEdit = (period) => {
    setDialogError('')
    setCurrentPeriod({ ...period })
    setEditDialogOpen(true)
  }

  const handleSave = async () => {
    if (saving) return
    setDialogError('')
    if (!currentPeriod.name.trim()) {
      setDialogError('Period name is required.')
      return
    }

    if (currentPeriod.schedule?.type === 'cron') {
      const cronRegex = /^(\*|([0-5]?\d)(-[0-5]?\d)?(,\d+)*(\/\d+)?) (\*|([01]?\d|2[0-3])(-[01]?\d|2[0-3])?(,\d+)*(\/\d+)?) (\*|(0?[1-9]|[12]\d|3[01])(-(0?[1-9]|[12]\d|3[01]))?(,\d+)*(\/\d+)?) (\*|([1-9]|1[012])(-([1-9]|1[012]))?(,\d+)*(\/\d+)?) (\*|([0-6])(-[0-6])?(,\d+)*(\/\d+)?)$/;
      if (!cronRegex.test(currentPeriod.schedule.value)) {
        setDialogError('Invalid cron expression format (must be 5 fields).')
        return
      }
    }

    try {
      setSaving(true)
      if (currentPeriod.id) {
        // Update existing
        await automationAPI.updatePeriod(currentPeriod.id, currentPeriod)
        toast({
          title: "Success",
          description: "Period updated successfully"
        })
      } else {
        // Create new
        await automationAPI.createPeriod(currentPeriod)
        toast({
          title: "Success",
          description: "Period created successfully"
        })
      }
      setEditDialogOpen(false)
      loadData()
    } catch (err) {
      console.error('Failed to save period:', err)
      setDialogError(err.response?.data?.error || 'Failed to save period.')
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = (period) => {
    setDialogError('')
    setPeriodToDelete(period)
    setDeleteDialogOpen(true)
  }

  const confirmDelete = async event => {
    event.preventDefault()
    if (saving) return
    setDialogError('')
    setSaving(true)
    try {
      await automationAPI.deletePeriod(periodToDelete.id)
      toast({
        title: "Success",
        description: "Period deleted successfully"
      })
      setDeleteDialogOpen(false)
      loadData()
    } catch (err) {
      console.error('Failed to delete period:', err)
      setDialogError('Failed to delete period. Try again.')
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <div role="status" className="flex items-center justify-center gap-2 p-8">
        <Loader2 aria-hidden className="size-5 motion-safe:animate-spin" /> Loading periods…
      </div>
    )
  }

  if (failed) return <div role="alert" className="space-y-3">
    <p>Could not load automation periods.</p>
    <Button className="min-h-11" onClick={loadData}>Try again</Button>
  </div>

  return (
    <div className="space-y-6">
      {destination.pick && (
        <div id="choose-period" tabIndex={-1} className="rounded-lg border border-primary/40 bg-muted/40 p-4 text-sm">
          Edit a period to configure {destination.label}.
        </div>
      )}
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3 max-md:flex-col max-md:items-start">
            <div>
              <CardTitle>Automation Periods</CardTitle>
              <CardDescription>
                Create and manage automation periods with different schedules. Profiles are assigned per-channel.
              </CardDescription>
            </div>
            <Button className="max-md:min-h-11" onClick={handleCreate}>
              <Plus className="h-4 w-4 mr-2" />
              Create Period
            </Button>
          </div>
        </CardHeader>
        <CardContent className="max-md:px-3">
          {periods.length === 0 ? (
            <div className="text-center py-12 text-muted-foreground">
              <Calendar className="h-12 w-12 mx-auto mb-4 opacity-50" />
              <p className="text-lg mb-2">No automation periods configured</p>
              <p className="text-sm mb-4">Create your first automation period to get started</p>
              <Button className="max-md:min-h-11" onClick={handleCreate} variant="outline">
                <Plus className="h-4 w-4 mr-2" />
                Create Period
              </Button>
            </div>
          ) : (
            <div className="space-y-4">
              {periods.map((period) => compact ?
                <PeriodCard key={period.id} period={period} edit={handleEdit} remove={handleDelete} /> : (
                <div
                  key={period.id}
                  className="flex items-center justify-between p-4 border rounded-lg hover:bg-accent/50 transition-colors"
                >
                  <div className="min-w-0 flex-1 space-y-1 wrap-anywhere">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="font-semibold">{period.name}</h3>
                      <Badge variant="secondary">
                        {period.channel_count || 0} channel{period.channel_count !== 1 ? 's' : ''}
                      </Badge>
                      <PeriodStatus period={period} />
                    </div>
                    <div className="flex flex-wrap items-center gap-4 text-sm text-muted-foreground mt-2">
                      <div className="flex items-center gap-1">
                        <Clock className="h-4 w-4" />
                        {formatSchedule(period.schedule)}
                      </div>
                      <Badge variant="outline" className="font-normal text-xs text-muted-foreground w-fit">
                        Priority: {period.priority || 0}
                      </Badge>
                      {period.catch_up_missed_runs && (
                        <Badge variant="outline" className="font-normal text-xs text-muted-foreground w-fit">
                          Startup catch-up
                        </Badge>
                      )}
                      {Number(period.missed_run_grace_minutes || 0) > 0 && (
                        <Badge variant="outline" className="font-normal text-xs text-muted-foreground w-fit">
                          Missed-run grace: {period.missed_run_grace_minutes}m
                        </Badge>
                      )}
                    </div>
                    {period.last_skip && (
                      <div className="flex items-start gap-2 text-xs text-amber-600 dark:text-amber-400 mt-2">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                        <span>{formatLastSkip(period.last_skip)}</span>
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={'Edit ' + period.name}
                      title="Edit period"
                      onClick={() => handleEdit(period)}
                    >
                      <Edit2 className="h-4 w-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={'Delete ' + period.name}
                      title="Delete period"
                      onClick={() => handleDelete(period)}
                    >
                      <Trash2 className="h-4 w-4 text-destructive" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Edit/Create Dialog */}
      <Dialog open={editDialogOpen} onOpenChange={open => { if (!saving) setEditDialogOpen(open) }}>
        <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto max-md:p-4 max-md:[&_input]:min-h-11">
          <DialogHeader>
            <DialogTitle>
              {currentPeriod?.id ? 'Edit Automation Period' : 'Create Automation Period'}
            </DialogTitle>
            <DialogDescription>
              Configure the schedule for this automation period. Profiles will be assigned per-channel.
            </DialogDescription>
          </DialogHeader>

          {currentPeriod && (
            <div className="space-y-6">
              {/* Name */}
              <div className="space-y-2">
                <Label htmlFor="period-name">Period Name</Label>
                <Input
                  id="period-name"
                  placeholder="e.g., Evening Automation"
                  value={currentPeriod.name}
                  onChange={(e) => setCurrentPeriod({ ...currentPeriod, name: e.target.value })}
                />
              </div>

              {/* Schedule Configuration */}
              <div className="space-y-2">
                <Label>Schedule</Label>
                <Tabs
                  value={currentPeriod.schedule?.type || 'interval'}
                  onValueChange={(type) => {
                    const value = type === 'interval' ? 60 : '*/60 * * * *'
                    setCurrentPeriod({
                      ...currentPeriod,
                      schedule: { type, value }
                    })
                  }}
                >
                  <TabsList className="grid w-full grid-cols-2 max-md:h-auto" aria-label="Schedule type">
                    <TabsTrigger className="max-md:min-h-11 max-md:px-1 max-md:whitespace-normal" value="interval">Interval (Minutes)</TabsTrigger>
                    <TabsTrigger className="max-md:min-h-11 max-md:px-1 max-md:whitespace-normal" value="cron">Cron Expression</TabsTrigger>
                  </TabsList>

                  <TabsContent value="interval" className="space-y-2">
                    <div className="flex items-center gap-2">
                      <Input
                        aria-label="Interval in minutes"
                        type="number"
                        min="1"
                        max="1440"
                        className="max-w-[120px]"
                        value={currentPeriod.schedule?.type === 'interval' ? currentPeriod.schedule.value : 60}
                        onChange={(e) => setCurrentPeriod({
                          ...currentPeriod,
                          schedule: { type: 'interval', value: parseInt(e.target.value) || 60 }
                        })}
                      />
                      <span className="text-sm text-muted-foreground">minutes</span>
                    </div>
                    <p className="text-xs text-muted-foreground">
                      How often to run the automation cycle
                    </p>
                  </TabsContent>

                  <TabsContent value="cron" className="space-y-2">
                    <Input
                      aria-label="Cron expression"
                      placeholder="*/60 * * * *"
                      value={currentPeriod.schedule?.type === 'cron' ? currentPeriod.schedule.value : ''}
                      onChange={(e) => setCurrentPeriod({
                        ...currentPeriod,
                        schedule: { type: 'cron', value: e.target.value }
                      })}
                    />
                    <p className="text-xs text-muted-foreground">
                      Standard 5-field cron expression (minute hour day month day-of-week)
                      <br />
                      Example: */30 * * * * = every 30 minutes
                    </p>
                  </TabsContent>
                </Tabs>
              </div>

              {/* Priority Configuration */}
              <div className="space-y-2">
                <Label htmlFor="period-priority">Priority</Label>
                <div className="flex items-center gap-2">
                  <Input
                    id="period-priority"
                    type="number"
                    min="0"
                    max="1000"
                    className="max-w-[120px]"
                    value={currentPeriod.priority || 0}
                    onChange={(e) => setCurrentPeriod({ ...currentPeriod, priority: parseInt(e.target.value) || 0 })}
                  />
                  <span className="text-xs text-muted-foreground">
                    Higher values take precedence when schedules overlap exactly.
                  </span>
                </div>
              </div>

              <div className="flex items-start justify-between gap-4 rounded-md border p-4">
                <div className="space-y-1">
                  <Label htmlFor="period-catch-up">Startup catch-up</Label>
                  <p className="text-xs text-muted-foreground leading-relaxed">
                    When no saved last-run timestamp exists for this period, include it once on the next scheduler pass instead of waiting for the next interval or cron block.
                  </p>
                </div>
                <Switch
                  id="period-catch-up"
                  checked={Boolean(currentPeriod.catch_up_missed_runs)}
                  onCheckedChange={(checked) => setCurrentPeriod({
                    ...currentPeriod,
                    catch_up_missed_runs: checked
                  })}
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="period-missed-run-grace">Missed-run grace</Label>
                <div className="flex items-center gap-2">
                  <Input
                    id="period-missed-run-grace"
                    type="number"
                    min="0"
                    max="1440"
                    className="max-w-[120px]"
                    value={currentPeriod.missed_run_grace_minutes || 0}
                    onChange={(e) => setCurrentPeriod({
                      ...currentPeriod,
                      missed_run_grace_minutes: Math.max(0, parseInt(e.target.value) || 0)
                    })}
                  />
                  <span className="text-sm text-muted-foreground">minutes</span>
                </div>
                <p className="text-xs text-muted-foreground">
                  0 keeps the existing schedule behavior. Positive values skip automatic missed runs that are noticed after this window.
                </p>
              </div>
            </div>
          )}

          {dialogError && <p role="alert" className="text-sm text-destructive wrap-anywhere">{dialogError}</p>}
          <DialogFooter className="gap-2 max-md:[&_button]:min-h-11">
            <Button variant="outline" disabled={saving} onClick={() => setEditDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleSave} disabled={saving}>
              {saving ? 'Saving…' : currentPeriod?.id ? 'Update' : 'Create'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete Confirmation Dialog */}
      <AlertDialog open={deleteDialogOpen} onOpenChange={open => { if (!saving) setDeleteDialogOpen(open) }}>
        <AlertDialogContent className="max-h-[90dvh] overflow-y-auto wrap-anywhere">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete Automation Period</AlertDialogTitle>
            <AlertDialogDescription>
              Are you sure you want to delete "{periodToDelete?.name}"?
              This will remove the period from all assigned channels.
              This action cannot be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {dialogError && <p role="alert" className="text-sm text-destructive">{dialogError}</p>}
          <AlertDialogFooter className="max-md:[&_button]:min-h-11">
            <AlertDialogCancel disabled={saving}>Cancel</AlertDialogCancel>
            <AlertDialogAction disabled={saving} onClick={confirmDelete} className="bg-destructive text-destructive-foreground hover:bg-destructive/90">
              {saving ? 'Deleting…' : 'Delete'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
