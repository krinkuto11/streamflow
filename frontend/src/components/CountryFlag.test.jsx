import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { NetworkText } from './NetworkPrivacy'
import { CountryFlag } from './CountryFlag'

describe('public IP country', () => {
  it('uses a bundled image for known country codes only', () => {
    const html = renderToStaticMarkup(<CountryFlag code="NL" />)
    expect(html).toContain('<img')
    expect(html).toContain('title=')
    expect(html).not.toContain('https://')
    for (const code of ['../foo', 'XX', 'ZZ', null]) {
      expect(renderToStaticMarkup(<CountryFlag code={code} />)).toBe('')
    }
  })
  it.each(['203.0.113.8', '2001:db8::1'])('hides flag and tooltip together with %s', ip => {
    const html = renderToStaticMarkup(<NetworkText prefix={<CountryFlag code="NL" />}>{ip}</NetworkText>)
    expect(html).toContain('[hidden endpoint]')
    expect(html).not.toContain('<img')
    expect(html).not.toContain(ip)
  })
})
