export function ProviderCheckResult({ stream }) {
  const check = stream?.provider_check
  if (!check?.mode) return null
  const label = { standard: 'Standard', basic: 'Basic', custom: 'Custom' }[check.mode]
  if (!label) return null
  const phases = [
    ['Queue', check.queue_s], ['Interrupted', check.preempted_s],
    ['Capacity wait', check.wait_s], ['Analysis', check.analysis_s], ['Last probe', check.probe_s],
    ['Visual', check.visual_s], ['Fallback', check.fallback_s],
    ['Recheck queue', check.recheck_queue_s], ['Recheck interrupted', check.recheck_preempted_s],
    ['Recheck wait', check.recheck_wait_s], ['Bitrate recheck', check.recheck_s],
  ].filter(([, value]) => Number.isFinite(value))

  return (
    <details className="mt-1 whitespace-normal text-xs font-normal text-muted-foreground">
      <summary className="cursor-pointer tabular-nums">
        {label} · {check.duration_s}s target{Number.isFinite(check.media_s) && ` · ${check.media_s}s sampled`}
      </summary>
      <div className="mt-1 min-w-36 space-y-0.5">
        {check.skipped?.length > 0 && <div>Off · {check.skipped.join(', ')}</div>}
        {Number.isInteger(check.retries) && <div>Retries · {check.retries}</div>}
        {phases.map(([name, value]) => (
          <div className="flex justify-between gap-2 tabular-nums" key={name}>
            <span>{name}</span><span>{value}s</span>
          </div>
        ))}
      </div>
    </details>
  )
}
