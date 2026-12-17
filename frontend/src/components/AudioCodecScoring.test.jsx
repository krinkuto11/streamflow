import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { AudioCodecScoring } from './AudioCodecScoring.jsx'
import { StreamScore } from './StreamScore.jsx'

describe('audio codec scoring', () => {
  it('starts neutral with labelled inputs and the two advanced groups collapsed', () => {
    const html = renderToStaticMarkup(<AudioCodecScoring />)
    const keys = ['eac3', 'ac3', 'aac', 'aac_latm', 'mp2', 'mp3', 'ac4', 'mpegh_3d_audio', 'dts',
      'truehd', 'opus', 'vorbis', 'flac', 'alac', 'pcm', 'wma', 'other']
    for (const key of keys) {
      expect(html).toContain('for="audio-codec-' + key + '"')
      expect(html).toContain('id="audio-codec-' + key + '"')
    }
    expect(html.match(/value="0"/g)).toHaveLength(keys.length)
    expect(html.match(/<details/g)).toHaveLength(2)
    expect(html).not.toContain('<details open')
    expect(html.indexOf('audio-codec-mp3')).toBeLessThan(html.indexOf('<details'))
    expect(html).toContain('Reset bonuses')
  })

  it('shows saved settings without assigning any other bonus', () => {
    const html = renderToStaticMarkup(<AudioCodecScoring values={{ eac3: 0.05, pcm: 0.1 }} />)
    expect(html).toMatch(/id="audio-codec-eac3"[^>]+value="0.05"/)
    expect(html).toMatch(/id="audio-codec-pcm"[^>]+value="0.1"/)
    expect(html).toMatch(/id="audio-codec-aac"[^>]+value="0"/)
  })

  it('explains the audio bonus separately from video codec points and adjustments', () => {
    const breakdown = { contributions: { codec: 0.08, audio: 0.05 }, sort_mode: 'quality' }
    const html = renderToStaticMarkup(<StreamScore breakdown={breakdown} score={0.13} audioCodec="ac3" />)
    expect(html).toContain('Audio (ac3)')
    expect(html).toContain('0.050')
    expect(html).toContain('0.080')
    expect(html).not.toContain('Adjustments')
    const legacy = renderToStaticMarkup(<StreamScore score={0.4} />)
    expect(legacy).toBe('0.40')
  })
})
