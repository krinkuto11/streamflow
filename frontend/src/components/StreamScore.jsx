import { preflightOrderLabels } from '@/lib/preflight-stream-details.js'

export function StreamScore({ score, breakdown, audioCodec }) {
  if (typeof score !== 'number') return '-'
  if (!breakdown?.contributions) return score.toFixed(2)
  const base = Object.values(breakdown.contributions).reduce((sum, points) => sum + points, 0)
  return <details>
    <summary className="cursor-pointer" aria-label={`Score ${score.toFixed(2)}, show calculation`}>{score.toFixed(2)}</summary>
    <dl className="space-y-1 py-2 text-left text-xs">
      {Object.entries(breakdown.contributions).map(([name, points]) =>
        <div key={name}><dt className="inline">
          {name === 'audio' ? 'Audio (' + (audioCodec || 'N/A') + ')' : <span className="capitalize">{name}</span>}{' '}
        </dt><dd className="inline">{points.toFixed(3)}</dd></div>)}
      {Math.abs(score - base) > 0.005 && <div>Adjustments {(score - base).toFixed(3)}</div>}
      {breakdown.historical_bitrate && <div>Bitrate points use the previous measurement.</div>}
      {breakdown.bits_per_pixel_frame != null && <div>Bits per pixel per frame {breakdown.bits_per_pixel_frame.toFixed(4)} (diagnostic)</div>}
      {breakdown.startup_time_ms != null && <div>First video frame {breakdown.startup_time_ms} ms</div>}
      <div>Order {preflightOrderLabels[breakdown.sort_mode] || breakdown.sort_mode}</div>
    </dl>
  </details>
}
