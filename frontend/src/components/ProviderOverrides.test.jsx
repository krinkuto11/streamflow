import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { ProviderOverrides } from './ProviderOverrides.jsx'
import {
  applyProviderOverride, prepareProviderOverride, providerChecks, providerNumbers, providerRows, toggleProvider,
} from '@/lib/provider-overrides.js'
import { prepareSilentAudioSettings } from '@/lib/silent-audio.js'

const scope = 'a'.repeat(64)
const accounts = [{ id: 501, name: 'Example' }, { id: '502', name: 'Example' }]
const basic = { mode: 'basic' }
const custom = { mode: 'custom', freeze_check_enabled: false, retries: 0 }
const overrides = { scope, accounts: { 501: custom, 503: basic } }
const render = (props = {}) => renderToStaticMarkup(
  <ProviderOverrides accounts={accounts} scope={scope} overrides={overrides} {...props} />
)

describe('Provider Overrides', () => {
  it('distinguishes providers with identical names and keeps assignments by ID after a rename', () => {
    const html = render()
    expect(html).toContain('Provider Overrides')
    expect(html).toContain('New providers inherit Standard')
    expect(html).toContain('for="provider-account-501"')
    expect(html).toContain('for="provider-account-502"')
    expect(html).toContain('Custom')
    expect(html).toContain('Standard')
    expect(html).toContain('Remove missing provider ID 503')
    const renamed = render({ accounts: [{ id: '501', name: 'Renamed' }] })
    expect(renamed).toContain('Renamed')
    expect(renamed).toContain('Custom')
    expect(renamed).not.toContain('Remove missing provider ID 501')
  })

  it('only accepts positive decimal account IDs and collapses duplicate numeric and string IDs', () => {
    const invalid = [null, 0, '01', '-1', 1.5, 'Example', '__proto__', Number.MAX_SAFE_INTEGER + 1]
    const rows = providerRows([...accounts, { id: '501', name: 'Renamed' }, ...invalid.map(id => ({ id }))])
    expect([...rows]).toEqual([['501', 'Renamed'], ['502', 'Example']])
  })

  it.each([undefined, '', 'not-a-scope', 'b'.repeat(64)])('blocks missing or changed connection scope %s', current => {
    const html = render({ scope: current })
    expect(html).toContain('Provider overrides are inactive')
    expect(html).toContain('Clear all assignments')
    expect(html).not.toContain('provider-account-')
    expect(html).not.toContain('Example')
    expect(applyProviderOverride(overrides, current, ['501'], basic)).toBe(overrides)
  })

  it('requires an explicit reset if the original scope is unknown', () => {
    const unscoped = { accounts: overrides.accounts }
    expect(render({ overrides: unscoped })).toContain('Clear all assignments')
    expect(applyProviderOverride(unscoped, scope, ['501'], basic)).toBe(unscoped)
    expect(render({ overrides: {} })).not.toContain('Clear all assignments')
    expect(applyProviderOverride({}, scope, ['501'], basic)).toEqual({ scope, accounts: { 501: basic } })
  })

  it('previews mixed assignments without silently choosing one', () => {
    const single = toggleProvider(null, '501', overrides.accounts)
    expect(single.settings).toEqual(custom)
    const mixed = toggleProvider(single, '502', overrides.accounts)
    expect(render({ draft: mixed })).toContain('Choose a mode')
    expect(prepareProviderOverride(mixed.settings).error).toBeTruthy()
    expect(toggleProvider(mixed, '502', overrides.accounts)).toEqual(single)
    expect(toggleProvider(single, '501', overrides.accounts)).toBeNull()
  })

  it('applies Basic to a selection while preserving missing providers and unrelated profile fields', () => {
    const first = { ids: ['501'], settings: { ...custom, mode: 'basic' }, dirty: true }
    const draft = toggleProvider(first, '502', overrides.accounts)
    const html = render({ draft })
    expect(html).toContain('Sample for 15 seconds')
    expect(html).toContain('shared bitrate recheck')
    expect(html).toContain('Apply to selection')
    const { value } = prepareProviderOverride(draft.settings)
    const changed = applyProviderOverride(overrides, scope, draft.ids, value)
    expect(changed).toEqual({ scope, accounts: { 501: basic, 502: basic, 503: basic } })
    expect(overrides.accounts[501]).toEqual(custom)
    const profile = { provider_overrides: changed, check_all_streams: true, m3u_priority: [502, 501] }
    expect(prepareSilentAudioSettings(profile).settings).toMatchObject(profile)
  })

  it('restores Standard and serializes the final removal as an empty object', () => {
    const { value } = prepareProviderOverride({ ...custom, mode: 'standard' })
    const withoutMissing = applyProviderOverride(overrides, scope, ['503'], value)
    expect(withoutMissing).toEqual({ scope, accounts: { 501: custom } })
    expect(applyProviderOverride(withoutMissing, scope, ['501'], value)).toEqual({})
  })

  it('renders labelled custom controls for all settings and shows an actionable validation error', () => {
    const settings = { ...custom, timeout: '121' }
    const html = render({ draft: { ids: ['501'], settings, dirty: true } })
    const fields = [...providerChecks.map(([key]) => key), ...providerNumbers.map(field => field.key), 'hardware_acceleration']
    for (const key of fields) {
      expect(html).toContain(`for="provider-${key}"`)
      expect(html).toContain(`id="provider-${key}"`)
    }
    expect(html).toContain('aria-invalid="true"')
    expect(html).toContain('Enter a whole number from 5 to 120 for Timeout (s)')
    expect(html).toContain('CPU only')
    expect(html).toContain('Configured')
  })

  it('keeps explicit off and zero values while omitting inherited fields', () => {
    expect(prepareProviderOverride({
      ...custom, retries: '0', ffmpeg_duration: '15', timeout: '', hardware_acceleration: undefined,
      blank_check_enabled: undefined, silent_audio_check_enabled: true,
    })).toEqual({ value: { ...custom, ffmpeg_duration: 15, silent_audio_check_enabled: true } })
    expect(prepareProviderOverride({ mode: 'custom' }).error).toContain('Standard')
    for (const hardware_acceleration of ['cpu', 'configured']) {
      const settings = { mode: 'custom', hardware_acceleration }
      expect(prepareProviderOverride(settings)).toEqual({ value: settings })
    }
  })

  it.each(providerNumbers)('validates whole numbers at both $key boundaries', ({ key, min, max }) => {
    for (const valid of [min, max]) {
      const settings = { mode: 'custom', [key]: valid }
      expect(prepareProviderOverride(settings)).toEqual({ value: settings })
    }
    for (const invalid of [min - 1, max + 1, min + 0.5, '1e1', 'abc']) {
      expect(prepareProviderOverride({ mode: 'custom', [key]: invalid }).error).toContain('whole number')
    }
  })
})
