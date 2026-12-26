import { ProfileScoreOptions } from '@/components/ProfileScoreOptions.jsx'
import { ProviderOverrides } from '@/components/ProviderOverrides.jsx'
import { SilentAudioSettings } from '@/components/SilentAudioSettings.jsx'
import { AudioHealthSettings } from '@/components/AudioHealthSettings.jsx'
import { prepareSilentAudioSettings, silentAudioDefaults } from '@/lib/silent-audio.js'
import { useState, useEffect, useRef } from 'react'
import { useLocation, useParams, useNavigate } from 'react-router-dom'
import { useUnsavedNavigation } from '@/hooks/use-unsaved-navigation.js'
import { useSettingTarget } from '@/hooks/use-setting-target.js'
import { findSection, profileFields, profilesLocation } from '@/lib/settings-navigation.js'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select.jsx'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Separator } from '@/components/ui/separator.jsx'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { Loader2, ArrowLeft, Save, AlertCircle, ArrowUp, ArrowDown, GripVertical } from 'lucide-react'
import { profileSections, ProfileSections } from '@/components/Automation/ProfileSections.jsx'
import { RunActions, validateRunActions, runActionStatus } from '@/components/Automation/RunActions.jsx'
import { ProfileImpact } from '@/components/Automation/ProfileTools.jsx'
import { ScorePreview } from '@/components/Automation/ScorePreview.jsx'
import { ActivePolicies, existingChannelChecks, profilePayload, SettingsView, useSettingsView } from '@/components/Automation/SettingsView.jsx'
import { AdaptiveIntervals, intervalError } from '@/components/Automation/AdaptiveIntervals.jsx'
import { ReliabilitySettings, reliabilityError } from '@/components/Automation/ReliabilitySettings.jsx'
import { duplicateProfile, profileCreatedId } from '@/lib/profile-tools.js'
import { automationAPI, m3uAPI, playbackStabilityAPI } from '@/services/api.js'
import { AudioCodecScoring } from '@/components/AudioCodecScoring.jsx'
import { PlaybackStabilityScoring } from '@/components/PlaybackStability.jsx'
import { useToast } from '@/hooks/use-toast.js'
import { cn } from '@/lib/utils'
import { DndContext, closestCenter, KeyboardSensor, PointerSensor, useSensor, useSensors } from '@dnd-kit/core'
import { arrayMove, SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy, useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'

const DEFAULT_PROFILE = {
    name: '',
    description: '',
    m3u_update: {
        enabled: true,
        playlists: []
    },
    stream_matching: {
        enabled: true,
        validate_existing_streams: false,
        preserve_custom_streams: false
    },
    stream_checking: {
        enabled: true,
        allow_revive: true,
        remove_dead_streams: true,
        check_all_streams: false,
        loop_check_enabled: false,
        blank_check_enabled: false,
        freeze_check_enabled: false,
        require_audio_track: false,
        provider_overrides: {},
        ...silentAudioDefaults,
        stream_limit: 0,
        provider_stream_limit: 0,
        minimum_probe_completion_percent: 80,
        min_resolution: 'any',
        min_fps: 0,
        min_bitrate: 0,
        m3u_priority: [],
        m3u_priority_mode: 'absolute'
    },
    scoring_weights: {
        bitrate: 0.40,
        resolution: 0.35,
        fps: 0.15,
        codec: 0.10,
        prefer_h265: true,
        loop_penalty: 0,
        use_playback_stability: false,
        playback_stability_weight: 0.15
    },
    channel_visibility_automation: {
        enabled: false,
        hide_on_no_regex: false,
        hide_on_no_streams: false,
        hide_on_all_failed: false,
        unhide_on_recovered: true
    }
}


export default function AutomationProfileEditor() {
    const { profileId } = useParams()
    const navigate = useNavigate()
    const { toast } = useToast()
    const [loading, setLoading] = useState(true)
    const [saving, setSaving] = useState(false)
    const [profile, setProfile] = useState(null)
    const [m3uAccounts, setM3uAccounts] = useState([])
    const [providerAccounts, setProviderAccounts] = useState([])
    const [providerScope, setProviderScope] = useState(null)
    const [providerDraft, setProviderDraft] = useState(null)
    const { hash, search } = useLocation()
    const target = hash.slice(1)
    const sourceId = profileId === 'new' ? new URLSearchParams(search).get('copy') : null
    const returnTo = profilesLocation(sourceId || profileId)
    const requestedStep = findSection(profileFields, target)
    const view = useSettingsView(requestedStep && target)
    const [activeStep, setActiveStep] = useState(requestedStep || 'm3u_update')
    const savedProfile = useRef(null)
    const dirty = Boolean(providerDraft?.dirty || (profile && JSON.stringify(profile) !== savedProfile.current))
    const markSaved = useUnsavedNavigation(dirty, saving)
    useSettingTarget(requestedStep && target, !loading && requestedStep === activeStep, 'profile-active-settings')
    useEffect(() => {
        if (requestedStep) setActiveStep(requestedStep)
    }, [requestedStep, target])
    const [baseline, setBaseline] = useState(null)
    const loadProfile = (data, original) => {
        setBaseline(original ? { original, rendered: structuredClone(data) } : null)
        savedProfile.current = JSON.stringify(data)
        setProfile(data)
    }
    const [playbackRecording, setPlaybackRecording] = useState(false)
    const [playbackSettingsError, setPlaybackSettingsError] = useState(false)

    useEffect(() => {
        const controller = new AbortController()
        playbackStabilityAPI.getConfig({ signal: controller.signal }).then(({ data }) => {
            if (!controller.signal.aborted) setPlaybackRecording(data.enabled === true)
        }).catch(() => {
            if (!controller.signal.aborted) setPlaybackSettingsError(true)
        })
        return () => controller.abort()
    }, [])

    useEffect(() => {
        loadData()
    }, [profileId, sourceId])

    const loadData = async () => {
        try {
            setLoading(true)
            // Fetch M3U accounts for the selection list
            const m3uResponse = await m3uAPI.getAccounts({ params: { provider_checks: 1 } })
            setM3uAccounts(m3uResponse.data.accounts || [])
            setProviderAccounts(m3uResponse.data.provider_accounts || [])
            setProviderScope(m3uResponse.data.provider_scope)
            setProviderDraft(null)

            if (profileId === 'new' && !sourceId) {
                loadProfile({ ...DEFAULT_PROFILE })
            } else {
                try {
                    if (sourceId && !/^[a-zA-Z0-9_-]+$/.test(sourceId)) throw new Error('Invalid source')
                    const profileResponse = await automationAPI.getProfile(sourceId || profileId)
                    if (profileResponse.data) {
                        // Merge with defaults to ensure all config matrices exist for older profiles
                        const loadedProfile = sourceId ? duplicateProfile(profileResponse.data) : profileResponse.data
                        loadProfile({
                            ...DEFAULT_PROFILE,
                            ...loadedProfile,
                            m3u_update: {
                                ...DEFAULT_PROFILE.m3u_update,
                                enabled: false,
                                ...(loadedProfile.m3u_update || {})
                            },
                            stream_matching: {
                                ...DEFAULT_PROFILE.stream_matching,
                                enabled: false,
                                ...(loadedProfile.stream_matching || {})
                            },
                            stream_checking: existingChannelChecks(DEFAULT_PROFILE.stream_checking, loadedProfile.stream_checking),
                            scoring_weights: {
                                ...DEFAULT_PROFILE.scoring_weights,
                                ...(loadedProfile.scoring_weights || {})
                            },
                            channel_visibility_automation: {
                                ...DEFAULT_PROFILE.channel_visibility_automation,
                                ...(loadedProfile.channel_visibility_automation || {})
                            }
                        }, loadedProfile)
                    } else {
                        throw new Error('No profile data received')
                    }
                } catch (err) {
                    console.error('Failed to fetch profile:', err)
                    toast({
                        title: "Error",
                        description: "Profile not found or failed to load",
                        variant: "destructive"
                    })
                    navigate(profilesLocation())
                }
            }
        } catch (err) {
            console.error('Failed to load initial data:', err)
            toast({
                title: "Error",
                description: "Failed to load necessary data",
                variant: "destructive"
            })
        } finally {
            setLoading(false)
        }
    }

    const updateProfile = (field, value) => {
        setProfile(prev => {
            const newData = JSON.parse(JSON.stringify(prev))  // Deep clone — prevents nested object mutation via shared reference
            if (field.includes('.')) {
                const parts = field.split('.')
                let current = newData
                for (let i = 0; i < parts.length - 1; i++) {
                    const key = parts[i]
                    if (['__proto__', 'constructor', 'prototype'].includes(key)) {
                        continue; // Block prototype pollution
                    }
                    if (!current[key]) current[key] = {}
                    current = current[key]
                }
                if (!['__proto__', 'constructor', 'prototype'].includes(parts[parts.length - 1])) {
                    current[parts[parts.length - 1]] = value
                }
            } else {
                newData[field] = value
            }
            return newData
        })
    }

    const hasPendingProviderChanges = () => {
        if (!providerDraft?.dirty) return false
        if (view.basic) view.showFields()
        setActiveStep('stream_checking')
        toast({
            title: "Pending provider overrides",
            description: "In Provider Overrides, choose Apply to selection or Cancel before continuing.",
            variant: "destructive",
        })
        return true
    }

    const handleSave = async () => {
        if (hasPendingProviderChanges()) return
        const actionError = validateRunActions(profile.run_actions)
        if (actionError) {
            setActiveStep('run_actions')
            toast({ title: "Check Run Actions", description: actionError, variant: "destructive" })
            return
        }
        if (!profile.name) {
            toast({
                title: "Validation Error",
                description: "Profile name is required",
                variant: "destructive"
            })
            return
        }
        const checking = profile.stream_checking
        const intervalsError = checking.adaptive_intervals && intervalError(checking.adaptive_intervals)
        const policyError = intervalsError || reliabilityError(checking)
        if (policyError) {
            if (view.basic) view.showFields()
            setActiveStep('stream_checking')
            const id = intervalsError ? 'adaptive-options' : 'reliability-options'
            requestAnimationFrame(() => (document.getElementById(id) || document.getElementById('profile-active-settings'))?.focus())
            toast({ title: "Check profile settings", description: policyError, variant: "destructive" })
            return
        }
        const { settings, error } = prepareSilentAudioSettings(checking)
        if (error) {
            if (view.basic) view.showFields()
            setActiveStep('stream_checking')
            toast({ title: "Check silent audio settings", description: error, variant: "destructive" })
            return
        }
        const payload = profilePayload({ ...profile, stream_checking: settings }, baseline)
        try {
            setSaving(true)
            let returnId = profileId
            if (profileId === 'new') {
                const { data } = await automationAPI.createProfile(payload)
                returnId = profileCreatedId(data)
                toast({ title: "Success", description: "Profile created successfully" })
            } else {
                await automationAPI.updateProfile(profileId, payload)
                toast({ title: "Success", description: "Profile updated successfully" })
            }
            markSaved()
            navigate(profilesLocation(returnId))
        } catch (err) {
            toast({
                title: "Error",
                description: "Failed to save profile",
                variant: "destructive"
            })
        } finally {
            setSaving(false)
        }
    }

    if (!loading && !profile) {
        return <Button onClick={loadData} variant="outline">Retry loading profile</Button>
    }
    if (loading) {
        return (
            <div className="flex justify-center items-center h-[60vh]">
                <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
            </div>
        )
    }

    const channelVisibilityConfig = profile?.channel_visibility_automation || DEFAULT_PROFILE.channel_visibility_automation
    const noUsableStreamsVisibilityEnabled = channelVisibilityConfig.hide_on_no_streams === true
        || channelVisibilityConfig.hide_on_all_failed === true

    const sections = [...profileSections, {
        id: 'run_actions', label: 'Run Actions', description: 'Before and after Full Checks',
        status: runActionStatus(profile?.run_actions),
    }]
    const isStepEnabled = (stepId) => {
        if (stepId === 'run_actions') return true
        if (stepId === 'channel_visibility_automation') {
            return channelVisibilityConfig.enabled === true
        }
        return profile?.[stepId]?.enabled
    }

    const handleStepEnabledChange = (checked) => {
        if (activeStep === 'stream_checking' && !checked && hasPendingProviderChanges()) return
        if (activeStep === 'm3u_update' && checked) {
            setProfile(prev => ({
                ...prev,
                m3u_update: {
                    ...prev.m3u_update,
                    enabled: true,
                    playlists: m3uAccounts.map(a => a.id)
                }
            }))
        } else if (activeStep === 'stream_matching' && checked) {
            updateProfile('stream_matching.enabled', true)
        } else if (activeStep === 'channel_visibility_automation') {
            setProfile(prev => ({
                ...prev,
                channel_visibility_automation: {
                    ...DEFAULT_PROFILE.channel_visibility_automation,
                    ...(prev.channel_visibility_automation || {}),
                    enabled: checked
                }
            }))
        } else {
            updateProfile(`${activeStep}.enabled`, checked)
        }
    }

    const streamPriorityMode = profile?.stream_checking?.m3u_priority_mode || 'absolute'
    const playlistRankActive = ['absolute', 'same_resolution', 'playlist_score', 'score_playlist'].includes(streamPriorityMode)

    return (
        <div className="max-w-4xl mx-auto space-y-8">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex min-w-0 items-center gap-4 wrap-anywhere">
                    <Button variant="ghost" size="icon" aria-label="Return to profiles" onClick={() => navigate(returnTo)}>
                        <ArrowLeft className="h-5 w-5" />
                    </Button>
                    <div>
                        <h2 className="text-2xl font-bold tracking-tight">
                            {profileId === 'new' ? (sourceId ? 'Duplicate Profile' : 'Create Profile') : `Edit: ${profile.name}`}
                        </h2>
                        <p className="text-muted-foreground">{dirty ? 'Unsaved changes' : 'Configure how automation behaves for assigned channels.'}</p>
                    </div>
                </div>
                <Button onClick={handleSave} disabled={saving} className="min-w-[120px]">
                    {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
                    Save Changes
                </Button>
            </div>

            <SettingsView view={view} disabled={saving}>
                {profile.stream_checking.remove_dead_streams
                    ? 'Dead stream removal is on. To keep failed sources during tests, turn off Stream Checking → Remove Dead Streams From Channel. '
                    : 'Dead stream removal is off. '}
                Use Advanced for provider overrides, intervals and scoring.
            </SettingsView>
            <ProfileImpact key={profileId} profileId={profileId} />

            {/* Profile Header Card */}
            <Card>
                <CardHeader>
                    <CardTitle>Basic Information</CardTitle>
                    <CardDescription>Give your profile a name and description.</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-6 md:grid-cols-2">
                    <div className="space-y-2">
                        <Label htmlFor="name">Profile Name</Label>
                        <Input
                            id="name"
                            value={profile.name}
                            onChange={(e) => updateProfile('name', e.target.value)}
                            placeholder="e.g., Premium Sports"
                        />
                    </div>
                    <div className="space-y-2">
                        <Label htmlFor="description">Description</Label>
                        <Input
                            id="description"
                            value={profile.description}
                            onChange={(e) => updateProfile('description', e.target.value)}
                            placeholder="Brief description of this profile"
                        />
                    </div>
                </CardContent>
            </Card>

            <ProfileSections sections={sections} active={activeStep} isEnabled={isStepEnabled} onSelect={setActiveStep} />

            {/* Step Content Area */}
            <Card id="profile-active-settings" tabIndex={-1} className={cn("transition-all duration-300", isStepEnabled(activeStep) ? "min-h-[400px]" : "")}>
                <CardHeader>
                    <div className="flex flex-wrap items-center justify-between gap-3 mb-2">
                        <div>
                            <CardTitle>{sections.find(s => s.id === activeStep)?.label}</CardTitle>
                            <CardDescription>{requestedStep === activeStep && !isStepEnabled(activeStep)
                                ? 'Enable this step to configure ' + profileFields[requestedStep][target] + '.'
                                : 'Configure options for this automation step.'}</CardDescription>
                        </div>
                        {activeStep !== 'run_actions' && <div className="flex items-center gap-2">
                            <span className="text-sm font-medium">
                                {activeStep === 'channel_visibility_automation'
                                    ? (isStepEnabled(activeStep) ? 'Profile Enabled' : 'Profile Disabled')
                                    : (isStepEnabled(activeStep) ? 'Step Enabled' : 'Step Disabled')}
                            </span>
                            <Switch
                                aria-label={'Enable ' + profileSections.find(s => s.id === activeStep)?.label}
                                checked={Boolean(isStepEnabled(activeStep))}
                                onCheckedChange={handleStepEnabledChange}
                            />
                        </div>}
                    </div>
                </CardHeader>
                <CardContent className="space-y-6">
                    {activeStep === 'run_actions' && <RunActions value={profile.run_actions}
                        onChange={value => updateProfile('run_actions', value)} profileId={profileId} />}
                    {/* Step 1: Playlist Updating */}
                    {activeStep === 'm3u_update' && (
                        <div className="space-y-4">
                            <p className="text-sm text-muted-foreground">
                                Automatically pick up changes from M3U playlists for channels assigned to this profile.
                            </p>
                            {profile.m3u_update.enabled ? (
                                <div className="space-y-4 border rounded-lg p-4 bg-muted/30">
                                    <Label className="text-sm font-semibold">Playlists to Update</Label>
                                    <p className="text-xs text-muted-foreground mb-4">Select specific playlists to follow. Leave empty to update from any playlist that matches the channel.</p>
                                    <div className="grid gap-3 max-h-[300px] overflow-y-auto">
                                        {m3uAccounts.map(account => (
                                            <div key={account.id} className="flex items-center space-x-3 p-2 hover:bg-muted/50 rounded-md transition-colors">
                                                <Checkbox
                                                    id={`m3u-${account.id}`}
                                                    checked={profile.m3u_update.playlists.includes(account.id)}
                                                    onCheckedChange={(checked) => {
                                                        const current = profile.m3u_update.playlists
                                                        let newPlaylists = []
                                                        if (checked) {
                                                            newPlaylists = [...current, account.id]
                                                        } else {
                                                            newPlaylists = current.filter(id => id !== account.id)
                                                        }
                                                        if (newPlaylists.length === 0) {
                                                            setProfile(prev => ({
                                                                ...prev,
                                                                m3u_update: {
                                                                    ...prev.m3u_update,
                                                                    enabled: false,
                                                                    playlists: []
                                                                }
                                                            }))
                                                        } else {
                                                            updateProfile('m3u_update.playlists', newPlaylists)
                                                        }
                                                    }}
                                                />
                                                <Label htmlFor={`m3u-${account.id}`} className="flex-1 cursor-pointer font-medium">{account.name}</Label>
                                            </div>
                                        ))}
                                    </div>
                                </div>
                            ) : (
                                <div className="p-8 border-2 border-dashed rounded-lg text-center opacity-50">
                                    <AlertCircle className="h-12 w-12 text-muted-foreground mx-auto mb-4" />
                                    <p className="font-medium text-muted-foreground">Playlist Updating is Inactive</p>
                                    <p className="text-sm text-muted-foreground mt-1 text-muted-foreground">Changes to source playlists will not be automatically synchronized.</p>
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 2: Stream Matching */}
                    {activeStep === 'stream_matching' && (
                        <div className="space-y-4">
                            <p className="text-sm text-muted-foreground">
                                Use regex patterns to find and assign new streams to channels.
                            </p>
                            {profile.stream_matching.enabled ? (
                                <div className="space-y-4">
                                    <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                        <Switch
                                            id="validate_streams"
                                            checked={profile.stream_matching.validate_existing_streams}
                                            onCheckedChange={(checked) => updateProfile('stream_matching.validate_existing_streams', checked)}
                                        />
                                        <div className="space-y-0.5">
                                            <Label htmlFor="validate_streams" className="cursor-pointer font-medium">Validate Existing Streams</Label>
                                            <p className="text-[10px] text-muted-foreground">Remove streams that no longer match the channel's Regex rules.</p>
                                        </div>
                                    </div>
                                    <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                        <Switch
                                            id="preserve_custom_streams"
                                            checked={!!profile.stream_matching.preserve_custom_streams}
                                            onCheckedChange={(checked) => updateProfile('stream_matching.preserve_custom_streams', checked)}
                                        />
                                        <div className="space-y-0.5">
                                            <Label htmlFor="preserve_custom_streams" className="cursor-pointer font-medium">Keep Custom Streams</Label>
                                            <p className="text-[10px] text-muted-foreground">Never remove custom streams (e.g. a fallback stream added by a Dispatcharr plugin) during validation or stream checking; they stay last in the channel.</p>
                                        </div>
                                    </div>
                                </div>
                            ) : (
                                <div className="p-8 border-2 border-dashed rounded-lg text-center opacity-50">
                                    <AlertCircle className="h-12 w-12 text-muted-foreground mx-auto mb-4" />
                                    <p className="font-medium text-muted-foreground">Stream Matching is Inactive</p>
                                    <p className="text-sm text-muted-foreground mt-1 text-muted-foreground">Manual stream management will be required.</p>
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 3: Stream Checking */}
                    {activeStep === 'stream_checking' && (
                        <div className="space-y-2 pb-6">
                            <p className="text-sm text-muted-foreground mb-6">
                                Validate stream quality and availability during automation cycles.
                            </p>
                            {profile.stream_checking.enabled && (
                                <div className="grid gap-8">
                                    {view.basic && <ActivePolicies checking={profile.stream_checking} />}
                                    <div className={cn("grid gap-8", !view.basic && "md:grid-cols-2")}>
                                        <div className="space-y-4">
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="revive"
                                                    aria-describedby="revive-help"
                                                    checked={profile.stream_checking.allow_revive}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.allow_revive', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="revive" className="cursor-pointer font-medium">Allow Automatic Revive (Dead &rarr; Alive)</Label>
                                                    <p id="revive-help" className="text-[10px] text-muted-foreground">
                                                        Lets Stream Matching reassign failed streams and allows recovery when removal is on.
                                                        Streams removed for confirmed silence also need a fresh check that detects sound.
                                                    </p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="grace_period"
                                                    checked={profile.stream_checking.grace_period}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.grace_period', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="grace_period" className="cursor-pointer font-medium">Respect 2h Grace Period</Label>
                                                    <p className="text-[10px] text-muted-foreground">Skip re-analyzing streams checked within the last 2 hours.</p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="check_all_streams"
                                                    checked={profile.stream_checking.check_all_streams}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.check_all_streams', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="check_all_streams" className="cursor-pointer font-medium">Check All Streams in Channel</Label>
                                                    <p className="text-[10px] text-muted-foreground">Check all streams assigned to the channel, not just matched ones.</p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="remove_dead_streams"
                                                    aria-describedby="remove-dead-streams-help"
                                                    checked={profile.stream_checking.remove_dead_streams === true}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.remove_dead_streams', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="remove_dead_streams" className="cursor-pointer font-medium">Remove Dead Streams From Channel</Label>
                                                    <p id="remove-dead-streams-help" className="text-[10px] text-muted-foreground">
                                                        Turn off to keep failed streams at the end of the channel. A retained stream that passes a fresh check
                                                        regains normal scoring and ranking even when Allow Automatic Revive is off.
                                                        Stream limits and the separate silence policy still apply.
                                                    </p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="loop_check_enabled"
                                                    checked={profile.stream_checking.loop_check_enabled ?? false}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.loop_check_enabled', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="loop_check_enabled" className="cursor-pointer font-medium">Check scored streams for looping?</Label>
                                                    <p className="text-[10px] text-muted-foreground">Checks top 25% of streams with a score greater than 0.50</p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="blank_check_enabled"
                                                    checked={profile.stream_checking.blank_check_enabled ?? false}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.blank_check_enabled', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="blank_check_enabled" className="cursor-pointer font-medium">Check streams for blank screens</Label>
                                                    <p className="text-[10px] text-muted-foreground">Detected blank streams are marked dead and follow this profile&apos;s dead stream removal setting.</p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="freeze_check_enabled"
                                                    checked={profile.stream_checking.freeze_check_enabled ?? false}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.freeze_check_enabled', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="freeze_check_enabled" className="cursor-pointer font-medium">Check streams for frozen pictures</Label>
                                                    <p className="text-[10px] text-muted-foreground">Detected stuck-picture streams are marked dead and follow this profile&apos;s dead stream removal setting.</p>
                                                </div>
                                            </div>
                                            <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                                <Switch
                                                    id="require_audio_track"
                                                    checked={profile.stream_checking.require_audio_track ?? false}
                                                    onCheckedChange={(checked) => updateProfile('stream_checking.require_audio_track', checked)}
                                                />
                                                <div className="space-y-0.5">
                                                    <Label htmlFor="require_audio_track" className="cursor-pointer font-medium">Require an audio track</Label>
                                                    <p className="text-[10px] text-muted-foreground">
                                                        {profile.stream_checking.remove_dead_streams
                                                            ? 'Remove video streams that have no audio track from the channel.'
                                                            : 'Move video streams that have no audio track to the end of the channel.'}
                                                        {' '}A silent track still counts as audio. Inconclusive probes do not trigger this rule.
                                                    </p>
                                                </div>
                                            </div>

                                            <div hidden={view.basic} className="space-y-4">
                                            <SilentAudioSettings
                                                settings={profile.stream_checking}
                                                onChange={(key, value) => updateProfile(`stream_checking.${key}`, value)}
                                            />
                                            <AudioHealthSettings
                                                settings={profile.stream_checking}
                                                onChange={(key, value) => updateProfile(`stream_checking.${key}`, value)}
                                            />

                                            <ProviderOverrides
                                                accounts={providerAccounts}
                                                scope={providerScope}
                                                overrides={profile.stream_checking.provider_overrides}
                                                draft={providerDraft}
                                                onDraftChange={setProviderDraft}
                                                onChange={value => updateProfile('stream_checking.provider_overrides', value)}
                                            />
                                            </div>

                                            <div className="space-y-2">
                                                <Label htmlFor="s_limit">Stream Limit per Channel</Label>
                                                <Input
                                                    id="s_limit"
                                                    type="number"
                                                    min="0"
                                                    value={profile.stream_checking.stream_limit}
                                                    onChange={(e) => updateProfile('stream_checking.stream_limit', parseInt(e.target.value) || 0)}
                                                />
                                                <p className="text-[10px] text-muted-foreground">0 = Unlimited (Keep All Streams)</p>
                                            </div>

                                            <div hidden={view.basic} className="space-y-2">
                                                <Label htmlFor="provider_stream_limit">Provider Stream Cap</Label>
                                                <Input
                                                    id="provider_stream_limit"
                                                    type="number"
                                                    min="0"
                                                    step="1"
                                                    value={profile.stream_checking.provider_stream_limit ?? 0}
                                                    onChange={(e) => updateProfile('stream_checking.provider_stream_limit', Math.max(0, parseInt(e.target.value) || 0))}
                                                />
                                                <p className="text-[10px] text-muted-foreground">
                                                    0 = Disabled. Prefer up to this many streams per provider, then fill remaining channel slots with the best eligible streams even above this cap. Requires a Stream Limit per Channel greater than 0.
                                                </p>
                                            </div>

                                            <div hidden={view.basic} className="space-y-2">
                                                <Label htmlFor="minimum_probe_completion_percent">Minimum Probe Completion (%)</Label>
                                                <Input
                                                    id="minimum_probe_completion_percent"
                                                    type="number"
                                                    min="0"
                                                    max="100"
                                                    step="1"
                                                    value={profile.stream_checking.minimum_probe_completion_percent ?? 80}
                                                    onChange={(e) => updateProfile('stream_checking.minimum_probe_completion_percent', Math.max(0, Math.min(100, Number(e.target.value) || 0)))}
                                                />
                                                <p className="text-[10px] text-muted-foreground">
                                                    Advanced. Default: 80%. Minimum portion of the requested FFmpeg duration required before a probe is considered complete. Successful probes with reliable media timing and valid measurements can complete faster than real time. 0 disables only this duration check; errors and enabled blank/freeze checks still apply. Lower values can accept shorter samples.
                                                </p>
                                            </div>

                                            <div className="space-y-2">
                                                <Label id="minimum-quality" tabIndex={-1}>Minimum Quality Requirements</Label>
                                                <div className="grid grid-cols-2 gap-4">
                                                    <div className="space-y-2">
                                                        <Label className="text-xs">Resolution</Label>
                                                        <Select
                                                            value={profile.stream_checking.min_resolution}
                                                            onValueChange={(val) => updateProfile('stream_checking.min_resolution', val)}
                                                        >
                                                            <SelectTrigger><SelectValue /></SelectTrigger>
                                                            <SelectContent>
                                                                <SelectItem value="any">Any</SelectItem>
                                                                <SelectItem value="720p">720p+</SelectItem>
                                                                <SelectItem value="1080p">1080p+</SelectItem>
                                                                <SelectItem value="4k">4K+</SelectItem>
                                                            </SelectContent>
                                                        </Select>
                                                    </div>
                                                    <div className="space-y-2">
                                                        <Label className="text-xs">FPS</Label>
                                                        <Input
                                                            type="number"
                                                            value={profile.stream_checking.min_fps}
                                                            onChange={(e) => updateProfile('stream_checking.min_fps', parseInt(e.target.value) || 0)}
                                                        />
                                                    </div>
                                                    <div className="space-y-2">
                                                        <Label className="text-xs">Bitrate (kbps)</Label>
                                                        <Input
                                                            type="number"
                                                            value={profile.stream_checking.min_bitrate}
                                                            onChange={(e) => updateProfile('stream_checking.min_bitrate', parseInt(e.target.value) || 0)}
                                                        />
                                                    </div>
                                                </div>
                                            </div>
                                        </div>

                                        {/* M3U Priority Settings */}
                                        <div hidden={view.basic} className="space-y-4">
                                            <Label className="font-semibold block border-b pb-2">M3U Priority Settings</Label>
                                            <div className="space-y-2">
                                                <Label className="text-xs">Priority Mode</Label>
                                                <Select
                                                    value={streamPriorityMode}
                                                    onValueChange={(val) => updateProfile('stream_checking.m3u_priority_mode', val)}
                                                >
                                                    <SelectTrigger><SelectValue /></SelectTrigger>
                                                    <SelectContent>
                                                        <SelectItem value="absolute">Playlist Priority → Resolution → Score</SelectItem>
                                                        <SelectItem value="playlist_score">Playlist Priority → Score</SelectItem>
                                                        <SelectItem value="same_resolution">Resolution → Playlist Priority → Score</SelectItem>
                                                        <SelectItem value="equal">Resolution → Score</SelectItem>
                                                        <SelectItem value="score_playlist">Score → Playlist Priority</SelectItem>
                                                        <SelectItem value="quality">Score Only</SelectItem>
                                                    </SelectContent>
                                                </Select>
                                                <p className="text-xs text-muted-foreground">
                                                    {playlistRankActive
                                                        ? 'Playlist rank is applied by this mode.'
                                                        : 'Playlist rank is ignored by this mode.'}
                                                </p>
                                            </div>
                                            <div className={cn('space-y-2', !playlistRankActive && 'opacity-60')}>
                                                <Label className="text-xs">Playlist Priority Rank</Label>
                                                <div className="border rounded-md divide-y overflow-hidden bg-background">
                                                    {(() => {
                                                        const allAvailableIds = m3uAccounts.map(a => a.id)
                                                        const pOrder = profile.stream_checking.m3u_priority || []
                                                        const sortedIds = [...new Set([...pOrder, ...allAvailableIds])]
                                                            .filter(id => allAvailableIds.includes(id))
                                                        return sortedIds.map((id, idx) => {
                                                            const acct = m3uAccounts.find(a => a.id === id)
                                                            return (
                                                                <div
                                                                    key={id}
                                                                    className="flex items-center justify-between p-2 text-sm group"
                                                                    aria-disabled={!playlistRankActive}
                                                                >
                                                                    <span className="truncate max-w-[150px]"><span className="text-muted-foreground mr-1">#{idx + 1}</span> {acct?.name}</span>
                                                                    <div className="flex gap-0.5">
                                                                        <Button
                                                                            variant="ghost"
                                                                            size="icon"
                                                                            className="h-6 w-6"
                                                                            disabled={!playlistRankActive || idx === 0}
                                                                            onClick={() => {
                                                                                const newOrder = [...sortedIds]
                                                                                const temp = newOrder[idx]
                                                                                newOrder[idx] = newOrder[idx - 1]
                                                                                newOrder[idx - 1] = temp
                                                                                updateProfile('stream_checking.m3u_priority', newOrder)
                                                                            }}
                                                                        >
                                                                            <ArrowUp className="h-3 w-3" />
                                                                        </Button>
                                                                        <Button
                                                                            variant="ghost"
                                                                            size="icon"
                                                                            className="h-6 w-6"
                                                                            disabled={!playlistRankActive || idx === sortedIds.length - 1}
                                                                            onClick={() => {
                                                                                const newOrder = [...sortedIds]
                                                                                const temp = newOrder[idx]
                                                                                newOrder[idx] = newOrder[idx + 1]
                                                                                newOrder[idx + 1] = temp
                                                                                updateProfile('stream_checking.m3u_priority', newOrder)
                                                                            }}
                                                                        >
                                                                            <ArrowDown className="h-3 w-3" />
                                                                        </Button>
                                                                    </div>
                                                                </div>
                                                            )
                                                        })
                                                    })()}
                                                </div>
                                            </div>
                                        </div>
                                    </div>

                                    <div id="adaptive-options" tabIndex={-1} hidden={view.basic}>
                                        <AdaptiveIntervals profile={profile} onChange={setProfile} />
                                    </div>
                                    <div id="reliability-options" tabIndex={-1} hidden={view.basic}>
                                        <ReliabilitySettings profile={profile} onChange={setProfile} />
                                    </div>
                                    {!view.basic && <Separator className="my-6" />}
                                    <div className="space-y-4" hidden={view.basic}>
                                        <div>
                                            <h4 className="font-semibold mb-1">Stream Quality Scoring</h4>
                                            <p className="text-xs text-muted-foreground">
                                                Adjust how different quality metrics are weighted when scoring streams
                                            </p>
                                        </div>
                                        <ProfileScoreOptions weights={profile.scoring_weights}
                                            onChange={value => updateProfile('scoring_weights', value)} />
                                        <div className="grid gap-4 md:grid-cols-2">
                                            <div className="space-y-2">
                                                <Label htmlFor="weight_bitrate" className="text-xs">Bitrate Weight</Label>
                                                <Input
                                                    id="weight_bitrate"
                                                    type="number"
                                                    step="0.05"
                                                    value={profile.scoring_weights.bitrate}
                                                    onChange={(e) => updateProfile('scoring_weights.bitrate', parseFloat(e.target.value) || 0)}
                                                    min={0}
                                                    max={1}
                                                />
                                            </div>
                                            <div className="space-y-2">
                                                <Label htmlFor="weight_resolution" className="text-xs">Resolution Weight</Label>
                                                <Input
                                                    id="weight_resolution"
                                                    type="number"
                                                    step="0.05"
                                                    value={profile.scoring_weights.resolution}
                                                    onChange={(e) => updateProfile('scoring_weights.resolution', parseFloat(e.target.value) || 0)}
                                                    min={0}
                                                    max={1}
                                                />
                                            </div>
                                            <div className="space-y-2">
                                                <Label htmlFor="weight_fps" className="text-xs">FPS Weight</Label>
                                                <Input
                                                    id="weight_fps"
                                                    type="number"
                                                    step="0.05"
                                                    value={profile.scoring_weights.fps}
                                                    onChange={(e) => updateProfile('scoring_weights.fps', parseFloat(e.target.value) || 0)}
                                                    min={0}
                                                    max={1}
                                                />
                                            </div>
                                            <div className="space-y-2">
                                                <Label htmlFor="weight_codec" className="text-xs">Video Codec Weight</Label>
                                                <Input
                                                    id="weight_codec"
                                                    type="number"
                                                    step="0.05"
                                                    value={profile.scoring_weights.codec}
                                                    onChange={(e) => updateProfile('scoring_weights.codec', parseFloat(e.target.value) || 0)}
                                                    min={0}
                                                    max={1}
                                                />
                                            </div>
                                            <div className="space-y-2">
                                                <Label htmlFor="weight_hdr" className="text-xs">HDR Weight</Label>
                                                <Input
                                                    id="weight_hdr"
                                                    type="number"
                                                    step="0.05"
                                                    value={profile.scoring_weights.hdr ?? 0.10}
                                                    onChange={(e) => updateProfile('scoring_weights.hdr', parseFloat(e.target.value) || 0)}
                                                    min={0}
                                                    max={1}
                                                />
                                            </div>
                                            <div className="space-y-2">
                                                <Label htmlFor="loop_penalty" className="text-xs">Looping Punishment</Label>
                                                <Input
                                                    id="loop_penalty"
                                                    type="number"
                                                    step="0.01"
                                                    value={profile.scoring_weights.loop_penalty ?? 0}
                                                    onChange={(e) => {
                                                        const val = parseFloat(e.target.value) || 0
                                                        updateProfile('scoring_weights.loop_penalty', Math.min(0, Math.max(-0.25, val)))
                                                    }}
                                                    min={-0.25}
                                                    max={0}
                                                />
                                                <p className="text-[10px] text-muted-foreground">Score penalty for looping streams (0 = disabled, min -0.25)</p>
                                            </div>
                                        </div>
                                        <AudioCodecScoring values={profile.scoring_weights.audio_codecs}
                                            onChange={value => updateProfile('scoring_weights.audio_codecs', value)} />
                                        <PlaybackStabilityScoring weights={profile.scoring_weights}
                                            recordingEnabled={playbackRecording} loadError={playbackSettingsError}
                                            onChange={(key, value) => updateProfile(`scoring_weights.${key}`, value)} />
                                        <div className="flex items-center space-x-3 bg-muted/50 p-3 rounded-md">
                                            <Switch
                                                id="prefer_h265"
                                                checked={profile.scoring_weights.prefer_h265}
                                                onCheckedChange={(checked) => updateProfile('scoring_weights.prefer_h265', checked)}
                                            />
                                            <div className="space-y-0.5">
                                                <Label htmlFor="prefer_h265" className="cursor-pointer font-medium text-sm">Prefer H.265/HEVC</Label>
                                                <p className="text-[10px] text-muted-foreground">Give preference to H.265 codec over H.264</p>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            )}
                        </div>
                    )}

                    {activeStep === 'stream_checking' && (
                        <ScorePreview key={profileId} profileId={profileId} profile={profilePayload(profile, baseline)} pendingOverrides={providerDraft?.dirty} />
                    )}

                    {activeStep === 'channel_visibility_automation' && (
                        <div className="space-y-4">
                            <div className="space-y-4">
                                <Alert>
                                    <AlertCircle className="h-4 w-4" />
                                    <AlertTitle>Channels stay in Dispatcharr</AlertTitle>
                                    <AlertDescription>
                                        StreamFlow never deletes channels here. This profile only toggles Dispatcharr&apos;s Hidden from output flag (<code className="rounded bg-muted px-1 py-0.5">hidden_from_output</code>); recovery turns that flag off again.
                                    </AlertDescription>
                                </Alert>
                                <div className="grid gap-3 md:grid-cols-2">
                                    <div className="flex items-center justify-between rounded-md border p-4">
                                        <div className="space-y-0.5">
                                            <Label htmlFor="visibility_enabled" className="font-medium">Enabled</Label>
                                            <p className="text-xs text-muted-foreground">Allow this profile to manage output visibility.</p>
                                        </div>
                                        <Switch
                                            id="visibility_enabled"
                                            checked={channelVisibilityConfig.enabled === true}
                                            onCheckedChange={(checked) => updateProfile('channel_visibility_automation.enabled', checked)}
                                        />
                                    </div>
                                    <div className="flex items-center justify-between rounded-md border p-4">
                                        <div className="space-y-0.5">
                                            <Label htmlFor="visibility_no_regex" className="font-medium">No Regex</Label>
                                            <p className="text-xs text-muted-foreground">Hide channels without matching rules.</p>
                                        </div>
                                        <Switch
                                            id="visibility_no_regex"
                                            checked={channelVisibilityConfig.hide_on_no_regex === true}
                                            onCheckedChange={(checked) => updateProfile('channel_visibility_automation.hide_on_no_regex', checked)}
                                            disabled={channelVisibilityConfig.enabled !== true}
                                        />
                                    </div>
                                    <div className="flex items-center justify-between rounded-md border p-4">
                                        <div className="space-y-0.5">
                                            <Label htmlFor="visibility_no_usable_streams" className="font-medium">No Usable Streams</Label>
                                            <p className="text-xs text-muted-foreground">Hide channels when no streams are present or every checked stream fails.</p>
                                        </div>
                                        <Switch
                                            id="visibility_no_usable_streams"
                                            checked={noUsableStreamsVisibilityEnabled}
                                            onCheckedChange={(checked) => {
                                                setProfile(prev => ({
                                                    ...prev,
                                                    channel_visibility_automation: {
                                                        ...DEFAULT_PROFILE.channel_visibility_automation,
                                                        ...(prev.channel_visibility_automation || {}),
                                                        hide_on_no_streams: checked,
                                                        hide_on_all_failed: checked
                                                    }
                                                }))
                                            }}
                                            disabled={channelVisibilityConfig.enabled !== true}
                                        />
                                    </div>
                                </div>
                                <div className="flex items-center justify-between rounded-md border p-4">
                                    <div className="space-y-0.5">
                                        <Label htmlFor="visibility_recovered" className="font-medium">Recover Visible</Label>
                                        <p className="text-xs text-muted-foreground">Unhide StreamFlow-managed channels after recovery.</p>
                                    </div>
                                    <Switch
                                        id="visibility_recovered"
                                        checked={channelVisibilityConfig.unhide_on_recovered !== false}
                                        onCheckedChange={(checked) => updateProfile('channel_visibility_automation.unhide_on_recovered', checked)}
                                        disabled={channelVisibilityConfig.enabled !== true}
                                    />
                                </div>
                            </div>
                        </div>
                    )}
                </CardContent>
            </Card>

            <div className="flex justify-end gap-3 pt-4 border-t">
                <Button variant="outline" onClick={() => navigate(returnTo)}>Cancel</Button>
                <Button onClick={handleSave} disabled={saving}>
                    {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                    {profileId === 'new' ? 'Create Profile' : 'Save Changes'}
                </Button>
            </div>
        </div>
    )
}
