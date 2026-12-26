import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { automationAPI, streamCheckerAPI } from '@/services/api.js'
import { useVisiblePolling } from '@/hooks/use-visible-polling.js'
import { liveRun, readRunStatus } from '@/lib/live-run.js'

const RunContext = createContext(null)

export const useRunStatus = () => useContext(RunContext)

export function LiveBar({ view }) {
  if (!view.active && !view.unavailable) return null
  return <Link to="/#active-check" aria-label="View current check"
    className="sticky top-14 z-20 mb-4 flex min-h-11 items-center gap-2 rounded-lg border border-primary/40 bg-card px-3 py-2 text-sm shadow-sm hover:border-primary focus-visible:ring-2 focus-visible:ring-primary lg:top-2">
    <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-0.5">
      <strong>{view.active ? view.label : 'Check status unavailable'}</strong>
      {view.outdated && view.active && <span className="font-medium text-amber-700 dark:text-amber-400">Out of date</span>}
      {view.active && <>
        {view.percent != null && <span className="tabular-nums">{Math.round(view.percent)}%</span>}
        <span className="text-xs text-muted-foreground">{view.channels}</span>
        <span className="text-xs">{view.timing.remaining}</span>
      </>}
    </span>
    <ChevronRight className="size-4 shrink-0" aria-hidden="true" />
  </Link>
}

export function RunStatusProvider({ children, enabled }) {
  const { pathname } = useLocation()
  const [snapshot, setSnapshot] = useState({ loading: true })
  const interval = useRef(5000)
  const refresh = useVisiblePolling(async signal => {
    const next = await readRunStatus(automationAPI, streamCheckerAPI, signal)
    if (signal.aborted) return
    const now = Date.now()
    const view = liveRun(next.status, next.streamCheckerStatus, now)
    interval.current = view.active && !view.paused && !view.unavailable ? 1000 : 5000
    // Never combine results from different polls when one half is missing.
    setSnapshot(previous => view.unavailable && previous.updated
      ? { ...previous, stale: true }
      : { ...next, now, updated: view.unavailable ? null : now })
  }, () => interval.current, enabled)

  useEffect(() => {
    if (!snapshot.updated) return
    const timer = setTimeout(() => setSnapshot(old => ({ ...old, stale: true })), 12000)
    return () => clearTimeout(timer)
  }, [snapshot.updated])

  const view = liveRun(snapshot.status, snapshot.streamCheckerStatus, snapshot.now, snapshot.stale)
  return <RunContext.Provider value={{ ...snapshot, view, refresh }}>
    {enabled && !snapshot.loading && !['/', '/dashboard'].includes(pathname) && <LiveBar view={view} />}
    {children}
  </RunContext.Provider>
}
