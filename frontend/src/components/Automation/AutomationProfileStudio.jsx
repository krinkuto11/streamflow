import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSettingTarget } from '@/hooks/use-setting-target.js'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Button } from '@/components/ui/button.jsx'
import { ResultCard } from '@/components/ResultCard.jsx'
import { useCompactView } from '@/hooks/use-compact-view.js'
import { Label } from '@/components/ui/label.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import { Badge } from '@/components/ui/badge.jsx'
import { Separator } from '@/components/ui/separator.jsx'
import { Loader2, Plus, Pencil, Trash2, Copy } from 'lucide-react'
import { ProfileComparison } from './ProfileTools.jsx'
import { automationAPI, regexAPI } from '@/services/api.js'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { useToast } from '@/hooks/use-toast.js'
import {
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
} from "@/components/ui/table"

export function ProfileCards({ profiles, selected, deleting, toggleAll, toggle, edit, duplicate, remove }) {
    const selectable = profiles.filter(profile => profile.id !== 'default').length
    return <div className="space-y-3">
        {selectable > 0 && <label className="flex min-h-11 items-center gap-3 text-sm">
            <Checkbox disabled={deleting} checked={selected.length === selectable || (selected.length ? 'indeterminate' : false)}
                onCheckedChange={toggleAll} />
            Select all deletable profiles
        </label>}
        {profiles.map(profile => {
            const checking = profile.stream_checking
            const protectedProfile = profile.id === 'default'
            return <ResultCard key={profile.id} id={'profile-row-' + encodeURIComponent(profile.id)}
                title={profile.name} status={<Badge variant={checking?.enabled ? 'default' : 'secondary'}>
                    Checking {checking?.enabled ? 'on' : 'off'}
                </Badge>}
                reason={<>
                    Playlist updates {profile.m3u_update?.enabled ? 'on' : 'off'} · Matching {profile.stream_matching?.enabled ? 'on' : 'off'}
                    {!protectedProfile && <label className="flex min-h-11 items-center gap-3">
                        <Checkbox disabled={deleting} checked={selected.includes(profile.id)}
                            onCheckedChange={() => toggle(profile.id)} aria-label={'Select ' + profile.name + ' for bulk deletion'} />
                        Select for bulk deletion
                    </label>}
                </>}
                actions={<>
                    <Button size="sm" aria-label={'Edit ' + profile.name} onClick={() => edit(profile.id)}>Edit</Button>
                    <Button size="sm" variant="outline" aria-label={'Duplicate ' + profile.name}
                        onClick={() => duplicate(profile.id)}>Duplicate</Button>
                    {!protectedProfile && <Button size="sm" variant="outline" className="text-destructive" disabled={deleting}
                        aria-label={'Delete ' + profile.name} onClick={() => remove(profile.id)}>Delete</Button>}
                </>}>
                <p>Profile #{profile.id}{profile.description && ' · ' + profile.description}</p>
                <p>Minimum resolution {checking?.min_resolution || 'Any'} · Minimum bitrate {checking?.min_bitrate ? checking.min_bitrate + ' kbps' : 'Any'}</p>
            </ResultCard>
        })}
    </div>
}

export default function AutomationProfileStudio({ destination = {} }) {
    const compact = useCompactView()
    const [failed, setFailed] = useState(false)
    const [deleting, setDeleting] = useState(false)
    const [savingGlobal, setSavingGlobal] = useState(false)
    const [profiles, setProfiles] = useState([])
    const [loading, setLoading] = useState(true)
    const [selectedProfiles, setSelectedProfiles] = useState([])
    const [globalSettings, setGlobalSettings] = useState({
        regular_automation_enabled: false,
        playlist_update_interval_minutes: { type: 'interval', value: 5 }
    })
    const [regexGlobalSettings, setRegexGlobalSettings] = useState({
        case_sensitive: true,
        require_exact_match: false
    })
    const [savingRegexGlobalSettings, setSavingRegexGlobalSettings] = useState(false)

    const { toast } = useToast()
    const navigate = useNavigate()
    useSettingTarget(destination.pick ? 'choose-profile' : destination.row || destination.target, !loading)

    useEffect(() => {
        loadData()
    }, [])

    const loadData = async () => {
        try {
            setLoading(true)
            setFailed(false)
            const [profilesResponse, globalSettingsResponse, regexSettingsResponse] = await Promise.all([
                automationAPI.getProfiles(),
                automationAPI.getGlobalSettings(),
                regexAPI.getGlobalSettings()
            ])
            const available = Object.values(profilesResponse.data)
            setProfiles(available)
            setSelectedProfiles(ids => ids.filter(id => available.some(profile => profile.id === id)))
            setGlobalSettings(globalSettingsResponse.data || {
                regular_automation_enabled: false,
                playlist_update_interval_minutes: { type: 'interval', value: 5 }
            })
            setRegexGlobalSettings({
                case_sensitive: true,
                require_exact_match: false,
                ...(regexSettingsResponse.data || {})
            })
        } catch (err) {
            setFailed(true)
            console.error('Failed to load profiles:', err)
            toast({
                title: "Error",
                description: "Failed to load automation data",
                variant: "destructive"
            })
        } finally {
            setLoading(false)
        }
    }

    const handleCreateProfile = () => {
        navigate('/automation/profiles/new')
    }

    const updateGlobalSetting = async (key, value) => {
        try {
            setSavingGlobal(true)
            const newSettings = { ...globalSettings, [key]: value }
            setGlobalSettings(newSettings)
            await automationAPI.updateGlobalSettings({ [key]: value })
            toast({ title: "Settings Updated", description: "Global automation settings saved." })
        } catch (error) {
            console.error('Error updating global settings:', error)
            loadData()
            toast({ variant: "destructive", title: "Error", description: "Failed to update settings" })
        } finally {
            setSavingGlobal(false)
        }
    }

    const updateRegexGlobalSetting = async (key, value) => {
        const nextSettings = { ...regexGlobalSettings, [key]: value }
        const previousSettings = regexGlobalSettings

        try {
            setRegexGlobalSettings(nextSettings)
            setSavingRegexGlobalSettings(true)
            const response = await regexAPI.updateGlobalSettings({ [key]: value })
            setRegexGlobalSettings({
                case_sensitive: true,
                require_exact_match: false,
                ...(response.data?.settings || nextSettings)
            })
            toast({ title: "Settings Updated", description: "Global regex matching settings saved." })
        } catch (error) {
            console.error('Error updating regex global settings:', error)
            setRegexGlobalSettings(previousSettings)
            toast({ variant: "destructive", title: "Error", description: "Failed to update regex matching settings" })
        } finally {
            setSavingRegexGlobalSettings(false)
        }
    }

    const handleEditProfile = (profileId) => {
        const anchor = destination.pick ? '#' + destination.pick : ''
        navigate('/automation/profiles/' + encodeURIComponent(profileId) + anchor)
    }

    const duplicateProfile = profileId => navigate('/automation/profiles/new?copy=' + encodeURIComponent(profileId))

    const handleDeleteProfile = async (profileId) => {
        if (deleting || profileId === 'default') return
        const name = profiles.find(profile => profile.id === profileId)?.name
        if (!confirm(`Delete profile "${name || profileId}" and its assignments? This cannot be undone.`)) {
            return
        }

        try {
            setDeleting(true)
            await automationAPI.deleteProfile(profileId)
            toast({ title: "Success", description: "Profile deleted successfully" })
            loadData()
        } catch (err) {
            toast({ title: "Error", description: "Failed to delete profile", variant: "destructive" })
        } finally {
            setDeleting(false)
        }
    }

    const handleBulkDelete = async () => {
        if (deleting || selectedProfiles.length === 0) return

        const count = selectedProfiles.length
        if (!confirm(`Delete ${count} selected ${count === 1 ? 'profile and its' : 'profiles and their'} assignments? This cannot be undone.`)) {
            return
        }

        try {
            setDeleting(true)
            await automationAPI.bulkDeleteProfiles(selectedProfiles)
            toast({ title: "Success", description: `${selectedProfiles.length} profiles deleted successfully` })
            setSelectedProfiles([])
            loadData()
        } catch (err) {
            toast({ title: "Error", description: "Failed to delete profiles", variant: "destructive" })
        } finally {
            setDeleting(false)
        }
    }

    const toggleProfileSelection = (profileId) => {
        if (profileId === 'default') return // Cannot select default for deletion
        setSelectedProfiles(prev =>
            prev.includes(profileId)
                ? prev.filter(id => id !== profileId)
                : [...prev, profileId]
        )
    }

    const toggleAllSelection = () => {
        const deletableProfiles = profiles.filter(p => p.id !== 'default').map(p => p.id)
        if (selectedProfiles.length === deletableProfiles.length) {
            setSelectedProfiles([])
        } else {
            setSelectedProfiles(deletableProfiles)
        }
    }

    if (loading) {
        return (
            <div className="flex justify-center gap-2 p-8" role="status">
                <Loader2 aria-hidden className="h-5 w-5 motion-safe:animate-spin" /> Loading profiles…
            </div>
        )
    }

    if (failed) return <div role="alert" className="space-y-3">
        <p>Could not load automation profiles and settings.</p>
        <Button className="min-h-11" onClick={loadData}>Try again</Button>
    </div>

    return (
        <div className="space-y-6 pb-20">
            {destination.pick && (
                <div className="rounded-lg border border-primary/40 bg-muted/40 p-4">
                    <Label htmlFor="choose-profile">Choose a profile for {destination.label}</Label>
                    <select id="choose-profile" className="mt-2 block h-11 w-full rounded-md border bg-background px-3 text-sm text-foreground"
                        value="" onChange={event => { if (event.target.value) handleEditProfile(event.target.value) }}>
                        <option value="">{profiles.length ? 'Select a profile…' : 'Create a profile first'}</option>
                        {profiles.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
                    </select>
                </div>
            )}
            <div className="flex flex-wrap justify-between items-center gap-3">
                <div>
                    <h3 className="text-lg font-medium">Automation Profiles</h3>
                    <p className="text-sm text-muted-foreground">
                        Create profiles to define how channels are automated (matching, checking, etc.)
                    </p>
                </div>
                <div className="flex flex-wrap gap-2">
                    {selectedProfiles.length > 0 && (
                        <Button className="max-md:min-h-11" variant="destructive" disabled={deleting} onClick={handleBulkDelete}>
                            <Trash2 className="mr-2 h-4 w-4" />
                            Delete ({selectedProfiles.length})
                        </Button>
                    )}
                    <Button className="max-md:min-h-11" onClick={handleCreateProfile}>
                        <Plus className="mr-2 h-4 w-4" />
                        Create Profile
                    </Button>
                </div>
            </div>

            <ProfileComparison profiles={profiles} />

            {/* Global Settings Card */}
            <Card className="mb-6">
                <CardHeader>
                    <CardTitle>Global Automation Settings</CardTitle>
                    <CardDescription>These two global switches save immediately.</CardDescription>
                </CardHeader>
                <CardContent className="space-y-6">
                    <div className="flex items-center justify-between">
                        <div className="space-y-0.5">
                            <Label htmlFor="regular-automation" className="text-base">Enable Regular Automation</Label>
                            <p className="text-sm text-muted-foreground">Master switch for all automation features</p>
                        </div>
                        <Switch
                            id="regular-automation"
                            disabled={savingGlobal}
                            checked={globalSettings.regular_automation_enabled}
                            onCheckedChange={(checked) => updateGlobalSetting('regular_automation_enabled', checked)}
                        />
                    </div>
                    <Separator />
                    <div className="flex items-center justify-between">
                        <div className="space-y-0.5">
                            <Label htmlFor="case-sensitive-regex" className="text-base">Case Sensitive Regex Matching</Label>
                            <p className="text-sm text-muted-foreground">
                                Match channel regex patterns using exact uppercase and lowercase letters.
                            </p>
                        </div>
                        <Switch
                            id="case-sensitive-regex"
                            checked={Boolean(regexGlobalSettings.case_sensitive)}
                            disabled={savingRegexGlobalSettings}
                            onCheckedChange={(checked) => updateRegexGlobalSetting('case_sensitive', Boolean(checked))}
                        />
                    </div>
                </CardContent>
            </Card>

            {profiles.length === 0 ? <p role="status">No automation profiles configured.</p> : compact ?
                <ProfileCards profiles={profiles} selected={selectedProfiles} deleting={deleting}
                    toggleAll={toggleAllSelection} toggle={toggleProfileSelection} edit={handleEditProfile}
                    duplicate={duplicateProfile} remove={handleDeleteProfile} /> : <Card>
                <CardContent className="p-0">
                    <Table>
                        <TableHeader>
                            <TableRow>
                                <TableHead className="w-[40px]">
                                    <Checkbox
                                        aria-label="Select all deletable profiles"
                                        disabled={deleting || !profiles.some(p => p.id !== 'default')}
                                        checked={selectedProfiles.length > 0 && selectedProfiles.length === profiles.filter(p => p.id !== 'default').length}
                                        onCheckedChange={toggleAllSelection}
                                    />
                                </TableHead>
                                <TableHead>Profile Name</TableHead>
                                <TableHead className="text-center">PL Update</TableHead>
                                <TableHead className="text-center">Matching</TableHead>
                                <TableHead className="text-center">Checking</TableHead>
                                <TableHead>Min Res</TableHead>
                                <TableHead>Min Bitrate</TableHead>
                                <TableHead className="text-right">Actions</TableHead>
                            </TableRow>
                        </TableHeader>
                        <TableBody>
                            {profiles.map((profile) => (
                                <TableRow key={profile.id} tabIndex={-1} id={'profile-row-' + encodeURIComponent(profile.id)}
                                    className={selectedProfiles.includes(profile.id) ? "bg-muted/50" : ""}>
                                    <TableCell>
                                        <Checkbox
                                            aria-label={'Select ' + profile.name}
                                            disabled={deleting || profile.id === 'default'}
                                            checked={selectedProfiles.includes(profile.id)}
                                            onCheckedChange={() => toggleProfileSelection(profile.id)}
                                        />
                                    </TableCell>
                                    <TableCell>
                                        <div className="font-medium">{profile.name}</div>
                                        <div className="text-xs text-muted-foreground truncate max-w-[200px]">{profile.description}</div>
                                        <div className="mt-1 flex gap-1 xl:hidden">
                                            <Button size="sm" variant="outline" aria-label={'Edit ' + profile.name}
                                                onClick={() => handleEditProfile(profile.id)}>Edit</Button>
                                            <Button size="sm" variant="outline" aria-label={'Duplicate ' + profile.name}
                                                onClick={() => duplicateProfile(profile.id)}>Duplicate</Button>
                                        </div>
                                    </TableCell>
                                    <TableCell className="text-center">
                                        <Badge variant={profile.m3u_update?.enabled ? "default" : "secondary"}>
                                            {profile.m3u_update?.enabled ? "Yes" : "No"}
                                        </Badge>
                                    </TableCell>
                                    <TableCell className="text-center">
                                        <Badge variant={profile.stream_matching?.enabled ? "default" : "secondary"}>
                                            {profile.stream_matching?.enabled ? "Yes" : "No"}
                                        </Badge>
                                    </TableCell>
                                    <TableCell className="text-center">
                                        <Badge variant={profile.stream_checking?.enabled ? "default" : "secondary"}>
                                            {profile.stream_checking?.enabled ? "Yes" : "No"}
                                        </Badge>
                                    </TableCell>
                                    <TableCell>
                                        <span className="text-sm">{profile.stream_checking?.min_resolution || 'Any'}</span>
                                    </TableCell>
                                    <TableCell>
                                        <span className="text-sm">{profile.stream_checking?.min_bitrate ? `${profile.stream_checking.min_bitrate} kbps` : 'Any'}</span>
                                    </TableCell>
                                    <TableCell className="text-right">
                                        <div className="flex justify-end gap-1">
                                            <Button aria-label={'Edit ' + profile.name} title="Edit profile" variant="ghost" size="icon" className="hidden xl:inline-flex" onClick={() => handleEditProfile(profile.id)}>
                                                <Pencil className="h-4 w-4" />
                                            </Button>
                                            <Button aria-label={'Duplicate ' + profile.name} title="Duplicate profile" variant="ghost" size="icon"
                                                className="hidden xl:inline-flex" onClick={() => duplicateProfile(profile.id)}>
                                                <Copy className="h-4 w-4" />
                                            </Button>
                                            {profile.id !== 'default' && (
                                                <Button aria-label={'Delete ' + profile.name} title="Delete profile" variant="ghost" size="icon" disabled={deleting} className="text-destructive" onClick={() => handleDeleteProfile(profile.id)}>
                                                    <Trash2 className="h-4 w-4" />
                                                </Button>
                                            )}
                                        </div>
                                    </TableCell>
                                </TableRow>
                            ))}
                        </TableBody>
                    </Table>
                </CardContent>
            </Card>}
        </div>
    )
}
