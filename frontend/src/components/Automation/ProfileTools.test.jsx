import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ProfileSections } from './ProfileSections.jsx'
import { AssignmentPreview, ProfileComparison } from './ProfileTools.jsx'
import { duplicateProfile, profileComparison, profileCreatedId } from '@/lib/profile-tools.js'

const first = {
  id: '1', name: 'Example', stream_checking: { enabled: false, m3u_priority: [1, 2],
    provider_overrides: { '3': { blank_check_enabled: true } } },
  channel_assignments: [4], run_actions: { before: ['restart'] },
}

describe('profile tools', () => {
  it('keeps every section keyboard accessible and separates selection from enabled status', () => {
    const html = renderToStaticMarkup(<ProfileSections active="stream_checking"
      isEnabled={id => id === 'm3u_update'} />)
    expect(html.match(/<button/g)).toHaveLength(4)
    expect(html.match(/aria-pressed="true"/g)).toHaveLength(1)
    expect(html.match(/>Disabled</g)).toHaveLength(3)
    expect(html).not.toContain(' disabled=')
    expect(html).toContain('aria-label="Configure Stream Checking" aria-pressed="true"')
    expect(html).toContain('aria-controls="profile-active-settings"')
  })
  it('duplicates a separate editable draft without identity, actions or assignments', () => {
    const copy = duplicateProfile(first)
    expect(copy).toEqual({ name: 'Example (copy)', description: '', stream_checking: first.stream_checking })
    copy.stream_checking.m3u_priority.reverse()
    expect(first.stream_checking.m3u_priority).toEqual([1, 2])
    expect(profileCreatedId('23')).toBe('23')
    expect(profileCreatedId({ id: '22' })).toBe('22')
  })
  it('compares nested fields, showing missing values and preserving list order', () => {
    const second = duplicateProfile(first)
    expect(profileComparison(first, second, true)).toEqual([])
    second.stream_checking.m3u_priority.reverse()
    second.stream_checking.provider_overrides['3'].blank_check_enabled = false
    const changes = profileComparison(first, second, true)
    expect(changes).toHaveLength(2)
    expect(changes[1]).toMatchObject({ left: 'On', right: 'Off' })
    expect(profileComparison(first, second, false)).toHaveLength(3)
    expect(profileComparison(first, {}, true)[0].right).toBe('Not set')
    expect(renderToStaticMarkup(<ProfileComparison profiles={[first]} />)).toContain('Create or duplicate')
  })
  it('shows the affected channels with distinct direct and inherited assignments', () => {
    const html = renderToStaticMarkup(<AssignmentPreview channels={[{ id: 2, name: 'Example channel',
      group_id: 7, assignments: [{ kind: 'Period', name: 'Night', period_id: '88', enabled: false, source: 'group' },
        { kind: 'EPG', source: 'channel' }] }]} />)
    expect(html).toContain('Assigned channels (1)')
    expect(html).toContain('Night (#88) (disabled) · Group #7')
    expect(html).toContain('EPG · Channel')
  })
})
