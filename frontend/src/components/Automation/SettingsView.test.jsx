import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { ActivePolicies, existingChannelChecks, profilePayload, SettingsView, useSettingsView } from './SettingsView.jsx'
import { RefreshIntervals, RunPolicy } from './SettingsFields.jsx'
import { searchSettings, settingCatalog, settingsLocation } from '@/lib/settings-navigation.js'
import { getOperatorHelpDetailTopic } from '@/lib/operator-help-content.js'

function Example({ target }) {
  const view = useSettingsView(target)
  return <>
    <SettingsView view={view}>Start with an hourly refresh.</SettingsView>
    <RefreshIntervals data={{}} basic={view.basic} />
    <RunPolicy data={{ allow_channel_overlap: true }} basic={view.basic} />
  </>
}

function render(target = null) {
  return renderToStaticMarkup(<MemoryRouter><Example target={target} /></MemoryRouter>)
}

describe('Settings view', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('keeps the existing full set of controls available by default', () => {
    const html = render()
    expect(html).toContain('Settings view')
    expect(html).toContain('id="udi-refresh-interval"')
    expect(html).toContain('id="allow-channel-overlap"')
  })

  it('enables automatic recovery by default and links search and help to the switch', () => {
    const renderSwitch = data => renderToStaticMarkup(<RunPolicy data={data} />)
      .match(/<button[^>]*id="auto-resume-full-check"[^>]*>/)?.[0]
    expect(renderSwitch({})).toContain('aria-checked="true"')
    expect(renderSwitch({ auto_resume_full_check: false })).toContain('aria-checked="false"')
    const setting = getOperatorHelpDetailTopic('automation-periods').settings.find(item =>
      item.name === 'Auto-resume Full Checks after restart')
    expect(setting.locationTo).toBe('/settings#auto-resume-full-check')
    expect(searchSettings(settingCatalog([]), 'resume restart')[0].to).toBe(setting.locationTo)
    expect(settingsLocation('#auto-resume-full-check')).toMatchObject({ tab: 'run-policy', target: 'auto-resume-full-check' })
  })

  it('uses the saved preference, reveals a deep link and leaves the preference unchanged', () => {
    const save = vi.fn()
    vi.stubGlobal('window', { localStorage: { getItem: () => 'Basic', setItem: save } })
    const html = render()
    expect(html).toContain('hourly refresh')
    expect(html).not.toContain('id="udi-refresh-interval"')
    expect(html).toContain('Experimental channel overlap is enabled')
    expect(html).not.toContain('id="allow-channel-overlap"')
    expect(html).not.toContain('id="auto-resume-full-check"')
    expect(render('auto-resume-full-check')).toContain('id="auto-resume-full-check"')
    expect(html).toContain('id="maintenance-window-start"')
    expect(render('allow-channel-overlap')).toContain('id="allow-channel-overlap"')
    expect(save).not.toHaveBeenCalled()
  })

  it('shows active advanced rules without modifying the draft', () => {
    const settings = { adaptive_intervals: { enabled: true }, reliability_enabled: true,
      provider_overrides: { accounts: { 33: {} } }, silent_audio_check_enabled: false }
    const before = structuredClone(settings)
    const html = renderToStaticMarkup(<ActivePolicies checking={settings} />)
    for (const text of ['Adaptive intervals', 'Reliability scoring', 'Provider overrides']) expect(html).toContain(text)
    expect(html).not.toContain('Silent audio detection')
    expect(settings).toEqual(before)
  })

  it('keeps deletion opt-in when an older profile omits the switch and discloses independent silence removal', () => {
    const defaults = { remove_dead_streams: true }
    for (const saved of [undefined, {}, { remove_dead_streams: false }]) {
      expect(existingChannelChecks(defaults, saved).remove_dead_streams).toBe(false)
    }
    expect(existingChannelChecks(defaults, defaults).remove_dead_streams).toBe(true)
    expect(renderToStaticMarkup(<ActivePolicies checking={{ silent_audio_check_enabled: true, silent_audio_action: 'remove' }} />))
      .toContain('removed even when dead stream removal is off')
  })

  it('does not save suggested weights or activate missing steps in a sparse profile', () => {
    const original = { name: 'Test', stream_checking: { enabled: true, stream_limit: 0 } }
    const rendered = { ...original, stream_checking: { ...original.stream_checking, remove_dead_streams: false },
      m3u_update: { enabled: false }, scoring_weights: { bitrate: 0.4 } }
    const baseline = { original, rendered }
    expect(profilePayload({ ...rendered, name: 'New' }, baseline)).toEqual({ ...original, name: 'New' })
    const edited = { ...rendered, stream_checking: { ...rendered.stream_checking, grace_period: true } }
    expect(profilePayload(edited, baseline)).toEqual({
      ...original, stream_checking: { ...original.stream_checking, grace_period: true },
    })
    expect(profilePayload({ ...edited, scoring_weights: { bitrate: 0.2 } }, baseline).scoring_weights).toEqual({ bitrate: 0.2 })
    expect(profilePayload(rendered, null)).toBe(rendered)
  })

  it('finds both profile rules without selecting a profile implicitly', () => {
    for (const [phrase, id] of [['adaptive intervals', 'adaptive-options'], ['reliability scoring', 'reliability-options']]) {
      const match = searchSettings(settingCatalog([]), phrase)[0]
      expect(match.to).toBe('/settings#profiles/' + id)
      expect(settingsLocation('#profiles/' + id)).toMatchObject({ pane: 'profiles', pick: id })
    }
  })
})
