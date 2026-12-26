import { describe, expect, it } from 'vitest'
import { operatorHelpDetailTopics } from './operator-help-content.js'
import { findSection, profileFields, profilesLocation, searchSettings, settingCatalog, settingsLocation } from './settings-navigation.js'

const catalog = settingCatalog(operatorHelpDetailTopics)

describe('settings destinations', () => {
  it('resolves legacy URLs, profile returns and unknown fragments', () => {
    expect(settingsLocation('#connection').tab).toBe('connection')
    expect(settingsLocation('#scheduling').tab).toBe('run-policy')
    expect(settingsLocation('#periods').pane).toBe('periods')
    expect(settingsLocation('#system-health').tab).toBe('system-health')
    expect(settingsLocation('#missing').tab).toBe('general')
    expect(settingsLocation('#constructor').tab).toBe('general')
    expect(profilesLocation('new')).toBe('/settings#profiles')
    expect(settingsLocation(new URL(profilesLocation('p 1'), 'https://test.local').hash)).toMatchObject({
      pane: 'profiles', tab: 'automation', row: 'profile-row-p%201',
    })
  })

  it('links every editable help entry to a concrete target', () => {
    for (const topic of operatorHelpDetailTopics) {
      for (const item of topic.settings.filter(item => item.controlType === 'Visible UI setting')) {
        expect(item.locationTo, item.name).toMatch(/^\/[^#]+#[a-zA-Z0-9_/-]+$/)
        if (item.locationTo.startsWith('/settings#')) {
          const destination = settingsLocation(item.locationTo.slice(9))
          expect(destination.pick || destination.target, item.name).toBeTruthy()
        }
      }
    }
  })

  it('offers the same profile selector from help and silence search', () => {
    const match = searchSettings(catalog, ' Silence ')[0]
    const guide = operatorHelpDetailTopics.find(topic => topic.id === 'automation-periods')
    expect(match.to).toBe(guide.settings.find(setting => setting.name === 'Detect silent audio').locationTo)
    const selection = settingsLocation(match.to.slice(9))
    expect(selection).toMatchObject({ pane: 'profiles', tab: 'automation', pick: 'silent_audio_check_enabled' })
    expect(findSection(profileFields, selection.pick)).toBe('stream_checking')
  })

  it('finds the actual setting in Run Policy and supports related settings across pages', () => {
    const [match] = searchSettings(catalog, 'maintenance WINDOW')
    expect(settingsLocation(match.to.slice(9))).toMatchObject({ tab: 'run-policy', target: 'maintenance-window-enabled' })
    expect(searchSettings(catalog, 'cpu fallback')[0].to).toBe('/stream-checker#hardware_acceleration_fallback')
    expect(searchSettings(catalog, 'FreEze shadow')[0].to).toBe('/shadow-monitor#freeze_detection_enabled')
    expect(searchSettings(catalog, '  ')).toEqual([])
    expect(searchSettings(catalog, 'provider stream cap')[0].to).toBe('/settings#profiles/provider_stream_limit')
    expect(searchSettings(catalog, 'pre-start retries')[0].to).toBe('/teamarr-preflight#preflight-retries')
  })
})
