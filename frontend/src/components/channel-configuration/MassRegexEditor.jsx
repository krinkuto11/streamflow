import { useState } from 'react'
import { ArrowRight, Eye, Info, Loader2, Save, X } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert.jsx'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { Separator } from '@/components/ui/separator.jsx'
import { regexAPI } from '@/services/api.js'
import { toast } from '@/hooks/use-toast.js'
import { playlistPreview } from './commonRules.js'

export function MassRegexEditor({ selection, m3uAccounts, onCancel, onSave }) {
  const [massEditFindPattern, setMassEditFindPattern] = useState('')
  const [massEditReplacePattern, setMassEditReplacePattern] = useState('')
  const [massEditUseRegex, setMassEditUseRegex] = useState(false)
  const [massEditM3uAccounts, setMassEditM3uAccounts] = useState(null) // null = keep existing, array = update to selected
  const [preview, setPreview] = useState(null)
  const [loadingMassEditPreview, setLoadingMassEditPreview] = useState(false)
  const request = {
    ...selection,
    find_pattern: massEditFindPattern,
    replace_pattern: massEditReplacePattern,
    use_regex: massEditUseRegex,
    new_m3u_accounts: massEditM3uAccounts,
  }
  // Apply only the selection and options actually previewed.
  const key = JSON.stringify(request)
  const massEditPreview = preview?.key === key ? preview.data : null

  const handleMassEditPreview = async () => {
    setLoadingMassEditPreview(true)
    try {
      const { data } = await regexAPI.massEditPreview(request)
      setPreview({ data, key })
    } catch (error) {
      setPreview(null)
      toast({ title: 'Preview failed', description: error.response?.data?.error, variant: 'destructive' })
    } finally {
      setLoadingMassEditPreview(false)
    }
  }

  const handleApplyMassEdit = () => onSave(() => regexAPI.massEdit(request))

  return (
    <Card className="border-blue-200 dark:border-blue-800 bg-blue-50 dark:bg-blue-950">
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between">
          <CardTitle className="text-lg">Mass Find & Replace</CardTitle>
          <Button
            variant="ghost"
            size="sm"
            onClick={onCancel}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* Find/Replace Inputs */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="space-y-2">
            <Label htmlFor="mass-edit-find">Find Pattern</Label>
            <Input
              id="mass-edit-find"
              value={massEditFindPattern}
              onChange={(e) => setMassEditFindPattern(e.target.value)}
              placeholder="Enter text or regex to find"
              className="font-mono"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="mass-edit-replace">Replace With</Label>
            <Input
              id="mass-edit-replace"
              value={massEditReplacePattern}
              onChange={(e) => setMassEditReplacePattern(e.target.value)}
              placeholder="Enter replacement text"
              className="font-mono"
            />
          </div>
        </div>

        {/* Options */}
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <Checkbox
              id="mass-edit-use-regex"
              checked={massEditUseRegex}
              onCheckedChange={setMassEditUseRegex}
            />
            <label htmlFor="mass-edit-use-regex" className="text-sm cursor-pointer">
              Use Regular Expression
            </label>
          </div>
          {massEditUseRegex && (
            <Alert className="bg-blue-50 dark:bg-blue-950/50 border-blue-200 dark:border-blue-800">
              <Info className="h-4 w-4" />
              <AlertDescription className="text-xs">
                <strong>Regex replacement supports backreferences:</strong>
                <ul className="list-disc list-inside mt-1 space-y-0.5">
                  <li><code className="bg-background px-1 rounded">{`\\g<0>`}</code> - Full match (equivalent to $0)</li>
                  <li><code className="bg-background px-1 rounded">{`\\1, \\2, ...`}</code> - Capture groups</li>
                  <li><code className="bg-background px-1 rounded">{`\\g<name>`}</code> - Named groups</li>
                </ul>
                <div className="mt-2">
                  <strong>Example:</strong> Find: <code className="bg-background px-1 rounded">{`(\\w+)_HD`}</code>, Replace: <code className="bg-background px-1 rounded">{`\\1_4K`}</code> → Changes ESPN_HD to ESPN_4K
                </div>
              </AlertDescription>
            </Alert>
          )}
        </div>

        {/* M3U Account Selection */}
        <div className="space-y-2">
          <Label>Update Playlists (Optional)</Label>
          <div className="space-y-2 border rounded-lg p-3">
            <div className="flex items-center gap-2">
              <Checkbox
                id="mass-edit-keep-playlists"
                checked={massEditM3uAccounts === null}
                onCheckedChange={(checked) => {
                  setMassEditM3uAccounts(checked ? null : [])
                }}
              />
              <label htmlFor="mass-edit-keep-playlists" className="text-sm cursor-pointer">
                Keep Existing Playlists
              </label>
            </div>

            {massEditM3uAccounts !== null && (
              <>
                <Separator />
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="mass-edit-all-playlists"
                    checked={massEditM3uAccounts.length === 0}
                    onCheckedChange={(checked) => {
                      if (checked) {
                        setMassEditM3uAccounts([])
                      } else {
                        // Select first available playlist when unchecking "All"
                        const availablePlaylists = m3uAccounts.filter(acc => acc.id !== 'custom')
                        setMassEditM3uAccounts(availablePlaylists.length > 0 ? [availablePlaylists[0].id] : [])
                      }
                    }}
                  />
                  <label htmlFor="mass-edit-all-playlists" className="text-sm cursor-pointer">
                    All Playlists
                  </label>
                </div>

                {m3uAccounts.filter(acc => acc.id !== 'custom').map(account => (
                  <div key={account.id} className="flex items-center gap-2">
                    <Checkbox
                      id={`mass-edit-playlist-${account.id}`}
                      checked={massEditM3uAccounts.length > 0 && massEditM3uAccounts.includes(account.id)}
                      onCheckedChange={(checked) => {
                        if (checked) {
                          setMassEditM3uAccounts(prev => [...prev, account.id])
                        } else {
                          setMassEditM3uAccounts(prev => prev.filter(id => id !== account.id))
                        }
                      }}
                    />
                    <label htmlFor={`mass-edit-playlist-${account.id}`} className="text-sm cursor-pointer">
                      {account.name}
                    </label>
                  </div>
                ))}
              </>
            )}
          </div>
        </div>

        {/* Preview Button */}
        <div className="flex gap-2">
          <Button
            variant="outline"
            onClick={handleMassEditPreview}
            disabled={!massEditFindPattern.trim() || loadingMassEditPreview}
          >
            {loadingMassEditPreview ? (
              <>
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                Loading Preview...
              </>
            ) : (
              <>
                <Eye className="h-4 w-4 mr-2" />
                Preview Changes
              </>
            )}
          </Button>
          <Button
            onClick={handleApplyMassEdit}
            disabled={loadingMassEditPreview || !massEditFindPattern.trim() || !massEditPreview || massEditPreview.total_patterns_affected === 0}
          >
            <Save className="h-4 w-4 mr-2" />
            Apply Changes
          </Button>
        </div>

        {/* Preview Results */}
        {massEditPreview && (
          <div className="space-y-3 border rounded-lg p-4 bg-background">
            <div className="flex items-center justify-between">
              <h4 className="font-semibold">Preview Results</h4>
              <div className="text-sm text-muted-foreground">
                {massEditPreview.total_patterns_affected} pattern{massEditPreview.total_patterns_affected !== 1 ? 's' : ''} in {massEditPreview.total_channels_affected} channel{massEditPreview.total_channels_affected !== 1 ? 's' : ''}
              </div>
            </div>

            <div className="max-h-[300px] overflow-y-auto space-y-2">
              {massEditPreview.affected_channels.map(channelInfo => (
                <div key={channelInfo.channel_id} className="border rounded p-3 space-y-2">
                  <div className="font-medium text-sm">
                    {channelInfo.channel_name}
                    <span className="text-muted-foreground ml-2">({channelInfo.total_affected} pattern{channelInfo.total_affected !== 1 ? 's' : ''})</span>
                  </div>
                  <div className="space-y-1">
                    {channelInfo.affected_patterns.map((patternChange, idx) => (
                      <div key={idx} className="text-xs font-mono bg-muted p-2 rounded space-y-1">
                        <div className="font-sans text-muted-foreground">{playlistPreview(patternChange, m3uAccounts)}</div>
                        <div className="flex items-center gap-2">
                          <span className="text-red-600 dark:text-red-400 line-through">{patternChange.old_pattern}</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <ArrowRight className="h-3 w-3" />
                          <span className="text-green-600 dark:text-green-400">{patternChange.new_pattern}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
