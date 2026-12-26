import { useEffect, useMemo, useState } from 'react'

// Abort superseded requests. Some transports can still deliver a response after abort.
export async function resolveTelemetryRequest(request, signal, publish) {
  try {
    const data = await request.load(signal)
    if (!signal.aborted) publish({ request, data, loading: false, failed: false })
  } catch {
    if (!signal.aborted) publish({ request, data: null, loading: false, failed: true })
  }
}

export function currentTelemetryResult(request, result) {
  // Hide old data on the render that changes filters, before the next effect runs.
  return request && request === result?.request
    ? result
    : { data: null, loading: Boolean(request), failed: false }
}

/** Pass a stable callback bound to the current query, or null until ready. */
export function useTelemetryRequest(load) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState(null)
  const request = useMemo(() => load ? { load, attempt } : null, [load, attempt])
  useEffect(() => {
    if (!request) return
    const controller = new AbortController()
    resolveTelemetryRequest(request, controller.signal, setResult)
    return () => controller.abort()
  }, [request])

  return { ...currentTelemetryResult(request, result), retry: () => setAttempt(n => n + 1) }
}
