import { useState } from 'react'
import { ResultCard } from '@/components/ResultCard.jsx'
import { Button } from '@/components/ui/button.jsx'

const checkNames = {
  automation_run: 'Automation run',
  batch_stream_check: 'Batch check',
  single_channel_check: 'Single channel check',
}

export function CheckCards({ rows, openRun }) {
  const [limit, setLimit] = useState(10)
  return <section aria-label="Recent checks" className="space-y-3">
    {rows.slice(-limit).reverse().map(row => <ResultCard key={row.id}
      title={row.timeLabel} status={row.global_dead_count == null ? 'No failure count' : row.global_dead_count + ' failed'}
      reason={checkNames[row.run_type] + ' · ' + (row.total_streams ?? '—') + ' streams processed'}
      actions={<Button variant="outline" size="sm" onClick={() => openRun(row.id)}>Open run #{row.id}</Button>}>
      <p>{row.total_channels ?? '—'} channels · {row.global_revived_count ?? '—'} streams revived</p>
      <p>Duration {row.duration_seconds == null ? 'unavailable' : row.duration_seconds + ' s'}</p>
    </ResultCard>)}
    {rows.length > limit && <Button variant="outline" className="min-h-11"
      onClick={() => setLimit(n => n + 10)}>Show older checks</Button>}
  </section>
}

export function StreamCards({ rows, select }) {
  return <div className="space-y-3">
    <p className="text-sm text-muted-foreground">Distinct sources and sources with recorded failures in the last seven days.</p>
    {rows.map(row => <ResultCard key={row.provider_id ?? 'unknown'}
      title={row.provider_name} status={row.total_streams + ' distinct streams'}
      reason={row.dead_streams + ' with recorded failures · ' + row.avg_bitrate_kbps + ' kbps average'}
      actions={row.provider_id ? <Button variant="outline" size="sm"
        onClick={() => select(row.provider_id)}>Select account #{row.provider_id}</Button> : null}
      summary="Score and resolution">
      <p>Average quality score {row.avg_quality_score ?? '—'}</p>
      <dl className="divide-y">
        {['2160p', '1080p', '720p', '576p', 'SD'].map(resolution =>
          <div className="flex justify-between gap-2 py-1" key={resolution}>
            <dt>{resolution}</dt><dd>{row['res_' + resolution] ?? '—'}</dd>
          </div>)}
      </dl>
    </ResultCard>)}
  </div>
}
