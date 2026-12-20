import { useEffect, useState } from 'react'
import { Edit, Edit2, Loader2, Search, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { Checkbox } from '@/components/ui/checkbox.jsx'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { toast } from '@/hooks/use-toast.js'
import { regexAPI } from '@/services/api.js'
import { changeNotice, playlistLabel, selectionPayload } from './commonRules.js'
import { MassRegexEditor } from './MassRegexEditor.jsx'

async function fetchCommonRules(channels) {
  const { data } = await regexAPI.getCommonPatterns({ channel_ids: [...channels], by_playlist: true })
  if (!Array.isArray(data.patterns) || data.patterns.some(row => row.m3u_accounts === undefined)) {
    throw new Error('Missing playlist scope')
  }
  return data.patterns
}

export function CommonPatternsDialog({ selectedChannels, m3uAccounts, onPatternsReloaded, onOpenChange }) {
  const [commonPatterns, setCommonPatterns] = useState([])
  const [loadingCommonPatterns, setLoadingCommonPatterns] = useState(true)
  const [editingCommonPattern, setEditingCommonPattern] = useState(null)
  const [newCommonPattern, setNewCommonPattern] = useState('')
  const [newCommonPatternM3uAccounts, setNewCommonPatternM3uAccounts] = useState(null) // null = all playlists, array = selected playlists
  const [selectedCommonPatterns, setSelectedCommonPatterns] = useState(new Set())
  const [commonPatternsSearch, setCommonPatternsSearch] = useState('')
  const [saving, setSaving] = useState(false)
  const [massEditMode, setMassEditMode] = useState(false)
  const selectedRules = commonPatterns.filter((_, index) => selectedCommonPatterns.has(index))

  useEffect(() => {
    let cancelled = false
    fetchCommonRules(selectedChannels)
      .then(rows => {
        if (cancelled) return
        setCommonPatterns(rows)
        setLoadingCommonPatterns(false)
      })
      .catch(() => {
        if (cancelled) return
        toast({ title: 'Could not load common patterns', variant: 'destructive' })
        onOpenChange(false)
      })
    return () => { cancelled = true }
  }, [selectedChannels, onOpenChange])

  const save = async request => {
    if (saving) return
    setSaving(true)
    try {
      const { data } = await request()
      toast(changeNotice(data))
    } catch (error) {
      toast({ title: 'Could not confirm changes', description: error.response?.data?.error, variant: 'destructive' })
    }
    // A disconnected request can still commit. Refresh even on failure, and
    // clear row indices before the server can return a different sort order.
    setSelectedCommonPatterns(new Set())
    setEditingCommonPattern(null)
    setMassEditMode(false)
    try {
      const patterns = await regexAPI.getPatterns()
      onPatternsReloaded(patterns.data.patterns)
      const common = await fetchCommonRules(selectedChannels)
      setCommonPatterns(common)
    } catch {
      toast({ title: 'Reload the page to see the latest rules', variant: 'destructive' })
      onOpenChange(false)
    } finally {
      setSaving(false)
    }
  }

  const removeRules = rows => save(() =>
    regexAPI.deleteSelectedPatterns(selectionPayload(selectedChannels, rows))
  )

  const handleEditCommonPattern = () => save(() => {
    const { selected_patterns: [row] } = selectionPayload(selectedChannels, [editingCommonPattern])
    return regexAPI.bulkEditPattern({
      channel_ids: row.channel_ids.map(Number),
      old_pattern: row.pattern,
      old_m3u_accounts: row.m3u_accounts,
      new_pattern: newCommonPattern,
      new_m3u_accounts: newCommonPatternM3uAccounts ?? [],
    })
  })

  return (
    <Dialog open onOpenChange={open => { if (!saving) onOpenChange(open) }}>
      <DialogContent className="sm:max-w-[90vw] lg:max-w-[1200px] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Edit Common Regex Patterns</DialogTitle>
          <DialogDescription>
            Each row represents one pattern and its playlists. Changes apply only to the {selectedChannels.size} selected channel{selectedChannels.size !== 1 ? 's' : ''}.
          </DialogDescription>
        </DialogHeader>

        <fieldset disabled={saving} className="min-w-0 space-y-4 py-4">
          {/* Search bar */}
          {commonPatterns.length > 0 && (
            <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  placeholder="Search patterns..."
                  value={commonPatternsSearch}
                  onChange={(e) => setCommonPatternsSearch(e.target.value)}
                  className="pl-9"
                />
              </div>
              {selectedCommonPatterns.size > 0 && (
                <div className="flex gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setMassEditMode(!massEditMode)}
                  >
                    <Edit className="h-4 w-4 mr-2" />
                    Edit Selected ({selectedCommonPatterns.size})
                  </Button>
                  <Button
                    variant="destructive"
                    size="sm"
                    onClick={() => removeRules(selectedRules)}
                  >
                    <Trash2 className="h-4 w-4 mr-2" />
                    Delete Selected ({selectedCommonPatterns.size})
                  </Button>
                </div>
              )}
            </div>
          )}

          {massEditMode && selectedRules.length > 0 && (
            <MassRegexEditor
              key={[...selectedCommonPatterns].join(',')}
              selection={selectionPayload(selectedChannels, selectedRules)}
              m3uAccounts={m3uAccounts}
              onCancel={() => setMassEditMode(false)}
              onSave={save}
            />
          )}

          <div className="max-h-[500px] overflow-y-auto">
            {loadingCommonPatterns ? (
              <div className="flex items-center justify-center py-8">
                <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
              </div>
            ) : commonPatterns.length === 0 ? (
              <div className="text-center py-8 text-muted-foreground">
                No common patterns found across selected channels
              </div>
            ) : (
              <>
                {/* Select All Checkbox */}
                {(() => {
                  const filterPattern = (p) =>
                    p.pattern.toLowerCase().includes(commonPatternsSearch.toLowerCase())

                  const filteredData = commonPatterns
                    .map((p, idx) => ({ pattern: p, index: idx }))
                    .filter(({ pattern }) => filterPattern(pattern))

                  const filteredPatterns = filteredData.map(({ pattern }) => pattern)
                  const filteredIndices = filteredData.map(({ index }) => index)

                  const allFilteredSelected = filteredIndices.length > 0 &&
                    filteredIndices.every(idx => selectedCommonPatterns.has(idx))

                  return filteredPatterns.length > 0 && (
                    <>
                      <div className="flex items-center space-x-2 pb-3 border-b mb-3">
                        <Checkbox
                          id="select-all-common-patterns"
                          checked={allFilteredSelected}
                          onCheckedChange={(checked) => {
                            if (checked) {
                              // Select all filtered patterns
                              setSelectedCommonPatterns(new Set(filteredIndices))
                            } else {
                              // Deselect all
                              setSelectedCommonPatterns(new Set())
                            }
                          }}
                        />
                        <label htmlFor="select-all-common-patterns" className="text-sm font-medium cursor-pointer">
                          Select All {commonPatternsSearch ? `(${filteredPatterns.length} filtered)` : `(${commonPatterns.length})`}
                        </label>
                      </div>

                      <div className="space-y-3">
                        {filteredData.map(({ pattern: patternInfo, index: actualIndex }) => {
                          return (
                            <div key={actualIndex} className="border rounded-lg p-4 space-y-3">
                              {editingCommonPattern === patternInfo ? (
                                // Edit mode
                                <div className="space-y-3">
                                  <div className="space-y-2">
                                    <Label>New Pattern</Label>
                                    <Input
                                      value={newCommonPattern}
                                      onChange={(e) => setNewCommonPattern(e.target.value)}
                                      className="font-mono"
                                      placeholder="Enter new pattern"
                                    />
                                  </div>

                                  {/* M3U Account filter */}
                                  <div className="space-y-2">
                                    <Label>Playlists (M3U Accounts)</Label>
                                    <div className="space-y-2 border rounded-lg p-3">
                                      <div className="flex items-center gap-2">
                                        <Checkbox
                                          id="all-playlists-edit"
                                          checked={newCommonPatternM3uAccounts === null}
                                          onCheckedChange={(checked) => {
                                            if (checked) {
                                              setNewCommonPatternM3uAccounts(null)
                                            } else {
                                              // When unchecking "All", select first M3U account if available
                                              const availableAccounts = m3uAccounts.filter(acc => acc.id !== 'custom')
                                              if (availableAccounts.length > 0) {
                                                setNewCommonPatternM3uAccounts([availableAccounts[0].id])
                                              }
                                            }
                                          }}
                                        />
                                        <label
                                          htmlFor="all-playlists-edit"
                                          className="text-sm font-medium leading-none peer-disabled:cursor-not-allowed peer-disabled:opacity-70 cursor-pointer"
                                        >
                                          All Playlists
                                        </label>
                                      </div>

                                      {m3uAccounts.filter(acc => acc.id !== 'custom').map(account => (
                                        <div key={account.id} className="flex items-center gap-2">
                                          <Checkbox
                                            id={`playlist-edit-${account.id}`}
                                            checked={newCommonPatternM3uAccounts !== null && newCommonPatternM3uAccounts.includes(account.id)}
                                            onCheckedChange={(checked) => {
                                              if (checked) {
                                                setNewCommonPatternM3uAccounts(prev =>
                                                  prev === null ? [account.id] : [...prev, account.id]
                                                )
                                              } else {
                                                setNewCommonPatternM3uAccounts(prev => {
                                                  if (prev === null) return []
                                                  const updated = prev.filter(id => id !== account.id)
                                                  // Return null when all unchecked to mean "all playlists" (backend convention)
                                                  return updated.length === 0 ? null : updated
                                                })
                                              }
                                            }}
                                          />
                                          <label
                                            htmlFor={`playlist-edit-${account.id}`}
                                            className={`text-sm leading-none cursor-pointer ${newCommonPatternM3uAccounts === null ? 'text-muted-foreground' : ''}`}
                                          >
                                            {account.name}
                                          </label>
                                        </div>
                                      ))}
                                    </div>
                                  </div>

                                  <div className="flex gap-2 justify-end">
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      onClick={() => {
                                        setEditingCommonPattern(null)
                                        setNewCommonPattern('')
                                        setNewCommonPatternM3uAccounts(null)
                                      }}
                                    >
                                      Cancel
                                    </Button>
                                    <Button
                                      size="sm"
                                      onClick={handleEditCommonPattern}
                                      disabled={!newCommonPattern.trim()}
                                    >
                                      Save
                                    </Button>
                                  </div>
                                </div>
                              ) : (
                                // View mode
                                <div className="flex items-start gap-3">
                                  <Checkbox
                                    aria-label={patternInfo.pattern + " (" + playlistLabel(patternInfo, m3uAccounts) + ")"}
                                    checked={selectedCommonPatterns.has(actualIndex)}
                                    onCheckedChange={(checked) => {
                                      setSelectedCommonPatterns(prev => {
                                        const newSet = new Set(prev)
                                        if (checked) {
                                          newSet.add(actualIndex)
                                        } else {
                                          newSet.delete(actualIndex)
                                        }
                                        return newSet
                                      })
                                    }}
                                  />
                                  <div className="flex-1 min-w-0">
                                    <code className="text-sm break-all block">{patternInfo.pattern}</code>
                                    <div className="flex items-center flex-wrap gap-3 mt-2 text-xs text-muted-foreground">
                                      <span>{playlistLabel(patternInfo, m3uAccounts)}</span>
                                      <span>Used in {patternInfo.count} of {selectedChannels.size} channels ({patternInfo.percentage}%)</span>
                                    </div>
                                  </div>
                                  <div className="flex gap-1">
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      onClick={() => {
                                        setEditingCommonPattern(patternInfo)
                                        setNewCommonPattern(patternInfo.pattern)
                                        setNewCommonPatternM3uAccounts(patternInfo.m3u_accounts)
                                      }}
                                    >
                                      <Edit2 className="h-4 w-4" />
                                    </Button>
                                    <Button
                                      size="sm"
                                      variant="destructive"
                                      aria-label="Delete this rule"
                                      onClick={() => removeRules([patternInfo])}
                                    >
                                      <Trash2 className="h-4 w-4" />
                                    </Button>
                                  </div>
                                </div>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    </>
                  )
                })()}

                {commonPatterns.filter(p =>
                  p.pattern.toLowerCase().includes(commonPatternsSearch.toLowerCase())
                ).length === 0 && commonPatternsSearch && (
                    <div className="text-center py-8 text-muted-foreground">
                      No patterns match your search
                    </div>
                  )}
              </>
            )}
          </div>
        </fieldset>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
