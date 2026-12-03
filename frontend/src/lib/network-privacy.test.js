import { describe, expect, it } from 'vitest'
import { maskNetworkText } from './network-privacy.js'

describe('network values in screenshot mode', () => {
  it.each([
    '192.0.2.1:8080', '2001:db8:0:1::1', '[fe80::a%eth0]:9191',
    '::ffff:192.0.2.14', '::1', 'https://user:pass@example.org/live/token?key=abc',
    'udp://239.1.1.1:1234', '192.0.2.1:8000/live?token=secret', '[2001:db8::1]:90/secret', '2001:db8::2.',
  ])('masks %s including its endpoint details', value => {
    expect(maskNetworkText('connect ' + value + ' failed')).toBe('connect [hidden endpoint] failed')
  })
  it('keeps times and ordinary log text readable', () => {
    expect(maskNetworkText('12:34:56 stream 123 at 1080p')).toBe('12:34:56 stream 123 at 1080p')
  })
})
