import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ChannelDetailsLink } from '@/components/channel-details/ChannelDetailsLink.jsx'
import { ChevronRight, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog.jsx'
import { NetworkText } from '@/components/NetworkPrivacy.jsx'
import { api } from '@/services/api.js'

const categories = {
  working: 'Working', failed: 'Failed', quality: 'Quality issues',
  silence: 'Silence', blank: 'Black screen', freeze: 'Frozen picture', unchecked: 'Unverified',
}
const types = {
  automation_run: 'Full Check', batch_stream_check: 'Stream Checker queue', single_channel_check: 'Single channel check',
}

function useResults(runId, category, page, revision) {
  const [data, setData] = useState(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setData(null)
    api.get('/dashboard/results', {
      params: runId ? { run_id: runId, category, page } : undefined,
      signal: controller.signal,
    }).then(({ data }) => {
      if (controller.signal.aborted) return
      if (runId && (data.run_id !== runId || data.category !== category || data.page !== page)) {
        throw new Error('Unexpected results')
      }
      setData(data)
    }).catch(() => {
      if (!controller.signal.aborted) setData({ error: true })
    })
    return () => controller.abort()
  }, [runId, category, page, revision, attempt])
  return [data, () => setAttempt(n => n + 1)]
}

export function ResultButtons({ result, open }) {
  return <div className="grid gap-2 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-4">
    {Object.entries(categories).map(([key, label]) => {
      const missing = result.unverified[key]
      const unchecked = missing === result.total
      return <div className="rounded-lg border" key={key}>
        <button type="button" disabled={unchecked} onClick={() => open(key, label)}
          aria-label={label + ' ' + (unchecked ? 'not verified' : result.counts[key])}
          className="flex min-h-11 w-full items-center gap-2 rounded-lg px-3 py-2 text-sm enabled:cursor-pointer enabled:hover:bg-accent disabled:text-muted-foreground">
          <span className="flex-1 text-left">{label}</span>
          <strong className="tabular-nums">{unchecked ? 'Not verified' : result.counts[key]}</strong>
          {!unchecked && <ChevronRight className="size-4" aria-hidden="true" />}
        </button>
        {missing > 0 && <button type="button" className="mx-3 mb-2 cursor-pointer text-xs text-muted-foreground underline"
          aria-label={label + ' unverified ' + missing} onClick={() => open('unchecked_' + key, label + ' unverified')}>
          {missing} not checked or inconclusive
        </button>}
      </div>
    })}
  </div>
}

function ResultDialog({ selection, close, setPage }) {
  const { runId, category, label, page } = selection
  const [response, retry] = useResults(runId, category, page)
  const data = response?.page === page ? response : null
  return <Dialog open onOpenChange={open => { if (!open) close() }}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle>{label} · Run #{runId}</DialogTitle>
        <DialogDescription>{data ? data.matches + ' channel-stream results' : 'Saved check results'}</DialogDescription>
      </DialogHeader>
      {response?.error ? <div role="alert">This run could not be loaded. <Button onClick={retry}>Retry</Button></div>
        : !data ? <p role="status">Loading results…</p> : <>
          <Link className="inline-flex min-h-10 items-center text-sm font-medium underline underline-offset-4"
            to={'/changelog?' + new URLSearchParams({ run_id: runId, category })}>Open these results in Changelog</Link>
          {!data.items.length && <p>No results in this category.</p>}
          <ul className="max-h-[52vh] divide-y overflow-auto text-sm">
            {data.items.map((row, i) => <li key={i} className="py-2 wrap-anywhere">
              <ChannelDetailsLink channelId={row.channel_id} runId={runId} className="min-h-10 font-semibold">
                <NetworkText interactive={false}>{row.channel || 'Channel'}</NetworkText> #{row.channel_id}
              </ChannelDetailsLink>
              <p><NetworkText>{row.stream || 'Stream'}</NetworkText> #{row.stream_id ?? 'unknown'}</p>
              <p className="text-xs text-muted-foreground">{row.outcomes.map(tag => categories[tag]).join(' · ')}</p>
              {!!row.unverified.length && <p className="text-xs text-muted-foreground">
                Not verified · {row.unverified.map(tag => categories[tag]).join(', ')}
              </p>}
            </li>)}
          </ul>
          {data.matches > data.page_size && <div className="flex flex-wrap items-center justify-between gap-2">
            <Button variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</Button>
            <span>Page {page} of {Math.ceil(data.matches / data.page_size)}</span>
            <Button variant="outline" disabled={page * data.page_size >= data.matches} onClick={() => setPage(page + 1)}>Next</Button>
          </div>}
        </>}
    </DialogContent>
  </Dialog>
}

export default function QualityResults({ active }) {
  const [result, refresh] = useResults(null, null, null, active)
  const [params, setParams] = useSearchParams()
  const runId = Number(params.get('result_run'))
  const category = params.get('result_filter')
  const page = Number(params.get('result_page')) || 1
  const label = Object.hasOwn(categories, category) ? categories[category]
    : ['unchecked_silence', 'unchecked_freeze', 'unchecked_blank'].includes(category)
      ? categories[category.slice(10)] + ' unverified' : null
  const selection = Number.isSafeInteger(runId) && runId > 0 && label && Number.isSafeInteger(page) && page > 0
    ? { runId, category, label, page } : null
  function show(id, filter, target = 1) {
    const next = new URLSearchParams(params)
    if (id) {
      next.set('result_run', id)
      next.set('result_filter', filter)
      next.set('result_page', target)
    } else {
      for (const key of ['result_run', 'result_filter', 'result_page']) next.delete(key)
    }
    setParams(next, { replace: true, preventScrollReset: true })
  }
  return <section className="space-y-3 rounded-xl border bg-card p-4" aria-label="Saved stream results">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 className="font-semibold">Latest saved check</h2>
        {result?.run_id && <p className="text-xs text-muted-foreground">
          {types[result.type]} · Run #{result.run_id} · {result.timestamp && new Date(result.timestamp).toLocaleString()}
        </p>}
      </div>
      <Button variant="outline" size="sm" onClick={refresh} disabled={!result}>
        <RefreshCw className="mr-2 size-4" aria-hidden="true" />Refresh results
      </Button>
    </div>
    {active && <p className="text-sm text-muted-foreground">Current work appears here once its report is saved.</p>}
    {!result ? <p role="status">Loading saved results…</p>
      : result.error ? <p role="alert">Could not load saved results. Refresh to retry.</p>
        : !result.total ? <p className="text-sm">No stream results recorded for this check.</p> : <>
          <ResultButtons result={result} open={category => show(result.run_id, category)} />
          <p className="text-xs text-muted-foreground">
            Each channel and stream pair counts once. Issues may overlap. Unverified includes cached and skipped results.
          </p>
        </>}
    {selection && <ResultDialog key={runId + '/' + category} selection={selection} close={() => show()}
      setPage={target => show(runId, category, target)} />}
  </section>
}
