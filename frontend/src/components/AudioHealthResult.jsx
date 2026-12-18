const reasons = {
  no_audio_track: 'No audio track',
  filter_error: 'Audio filter failed',
  window_too_short: 'Sample too short',
  incomplete: 'Incomplete audio sample',
}

const labels = {
  left_silent: 'Silent left channel',
  right_silent: 'Silent right channel',
  quiet: 'Low mean level',
  loud: 'High mean level',
  full_scale: 'Peak reached full scale',
}

const level = value => value === null ? '−∞' : Number.isFinite(value) ? value : 'N/A'

export function AudioHealthResult({ stream, fallback = null }) {
  const report = stream.audio_health
  if (!report || stream.cached || stream.status === 'cached') return fallback
  if (report.reason !== 'none') {
    const reason = Object.hasOwn(reasons, report.reason) ? reasons[report.reason] : 'Inconclusive audio sample'
    return <span className="text-xs text-muted-foreground">{reason}</span>
  }
  const warnings = Array.isArray(report.warnings)
    ? report.warnings.filter(id => Object.hasOwn(labels, id))
    : []
  return (
    <div className="min-w-40 text-xs text-muted-foreground">
      {warnings.map(id => (
        <div className="font-medium text-amber-700 dark:text-amber-300" key={id}>{labels[id]}</div>
      ))}
      {report.stereo_tracks === 0 && <div>Stereo check unavailable</div>}
      {report.stereo_tracks > 0 && !warnings.some(id => id.endsWith('_silent')) && <div>No one-sided silence</div>}
      {report.tracks > 1 && ('mean_dbfs' in report || 'integrated_lufs' in report) && (
        <div>Highest values across {report.tracks} tracks</div>
      )}
      {Object.hasOwn(report, 'mean_dbfs') && (
        <div>Mean {level(report.mean_dbfs)} · Peak {level(report.peak_dbfs)} dBFS</div>
      )}
      {Object.hasOwn(report, 'integrated_lufs') && (
        <div>{Number.isFinite(report.integrated_lufs) ? `${report.integrated_lufs} LUFS` : 'LUFS unavailable'}</div>
      )}
    </div>
  )
}
