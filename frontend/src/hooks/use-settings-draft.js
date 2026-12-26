import { useEffect, useReducer, useRef, useState } from 'react'
import { automationAPI, dispatcharrAPI, openstreamAPI, sessionSettingsAPI, schedulingAPI, playbackStabilityAPI } from '@/services/api.js'
import { connectionTestReducer, editableSettings, settingsChanges, settingsErrors, changedFields } from '@/lib/settings-draft.js'
import { saveSettingsChanges } from '@/lib/settings-save.js'
import { useUnsavedNavigation } from './use-unsaved-navigation.js'

const clients = {
  automation: automationAPI,
  scheduling: schedulingAPI,
  monitoring: sessionSettingsAPI,
  connection: dispatcharrAPI,
  openstream: openstreamAPI,
  playback: playbackStabilityAPI,
}

const readers = {
  automation: automationAPI.getConfig,
  scheduling: schedulingAPI.getConfig,
  monitoring: sessionSettingsAPI.getSettings,
  connection: dispatcharrAPI.getConfig,
  openstream: openstreamAPI.getConfig,
  playback: playbackStabilityAPI.getConfig,
}

async function read(section) {
  const { data } = await readers[section]()
  if (!data || typeof data !== 'object') throw new Error('Settings unavailable')
  return editableSettings(section, data)
}

function useConnectionTest(section) {
  const [state, dispatch] = useReducer(connectionTestReducer, null)
  const test = async data => {
    const request = Symbol(section)
    dispatch({ type: 'testing', request })
    let result
    try {
      const response = await clients[section].testConnection(data)
      result = { success: response.data?.success !== false, message: response.data?.message || response.data?.error }
    } catch (error) {
      result = { success: false, message: error.response?.data?.error }
    }
    dispatch({ type: 'done', request, result })
  }
  return {
    ...state, test,
    invalidate: () => dispatch({ type: 'edited' }),
    clear: () => dispatch({ type: 'clear' }),
  }
}

export function useSettingsDraft() {
  const [draft, setDraft] = useState({})
  const [saved, setSaved] = useState({})
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState(null)
  const [playbackRevision, setPlaybackRevision] = useState(0)
  const loadVersion = useRef(0)
  const tests = { connection: useConnectionTest('connection'), openstream: useConnectionTest('openstream') }
  const changes = settingsChanges(saved, draft)
  const dirty = [...new Set(changes.map(item => item.section))]
  const unavailable = Object.keys(readers).filter(section => !draft[section])
  const errors = settingsErrors(Object.fromEntries(dirty.map(section => [section, draft[section]])))
  useUnsavedNavigation(dirty.length > 0, saving)

  async function loadMissing() {
    const version = ++loadVersion.current
    setLoading(true)
    const values = await Promise.allSettled(unavailable.map(read))
    if (version !== loadVersion.current) return
    const loaded = {}
    values.forEach((value, index) => {
      if (value.status === 'fulfilled') loaded[unavailable[index]] = value.value
    })
    setSaved(prev => ({ ...prev, ...loaded }))
    setDraft(prev => ({ ...prev, ...loaded }))
    setLoading(false)
  }

  useEffect(() => {
    loadMissing()
    return () => { loadVersion.current++ }
  }, [])

  const edit = (section, changes) => {
    tests[section]?.invalidate()
    setFeedback(null)
    setDraft(prev => ({ ...prev, [section]: { ...prev[section], ...changes } }))
  }

  const discard = () => {
    dirty.forEach(section => tests[section]?.invalidate())
    setDraft(saved)
    setFeedback(null)
  }

  async function save() {
    if (saving || !dirty.length || errors.length) return
    setSaving(true)
    setFeedback(null)
    try {
      const payload = { ...draft }
      // Never send stale unrelated switches, such as the scheduler master switch.
      if (dirty.includes('automation')) payload.automation = changedFields(changes, 'automation', draft.automation)
      const result = await saveSettingsChanges(dirty, payload, clients)
      const refreshed = {}
      const refreshFailed = []
      for (const section of result.saved) {
        refreshed[section] = draft[section]
        if (section === 'playback') setPlaybackRevision(value => value + 1)
        if (!tests[section]) continue
        tests[section].clear()
        // Credentials are write-only. A failed reload is not a failed save.
        try {
          refreshed[section] = await read(section)
        } catch {
          refreshFailed.push(section)
          refreshed[section] = null
        }
      }
      setDraft(prev => ({ ...prev, ...refreshed }))
      setSaved(prev => ({ ...prev, ...refreshed }))
      setFeedback({ ...result, refreshFailed })
    } finally {
      setSaving(false)
    }
  }

  return { draft, changes, dirty, loading, saving, feedback, unavailable, errors, playbackRevision,
    tests, edit, save, discard, loadMissing }
}
