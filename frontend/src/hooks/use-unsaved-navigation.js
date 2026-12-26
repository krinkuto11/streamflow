import { useEffect, useRef } from 'react'
import { useBlocker } from 'react-router-dom'

// Settings tabs switch by hash and keep their drafts mounted.
export function useUnsavedNavigation(dirty, saving) {
  const submitted = useRef(false)
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    (dirty || saving) && !submitted.current && currentLocation.pathname !== nextLocation.pathname
  )
  const handling = useRef(null)
  useEffect(() => {
    if (blocker.state !== 'blocked' || handling.current === blocker) return
    handling.current = blocker
    if (!saving && window.confirm('Discard unsaved changes and leave this page?')) blocker.proceed()
    else blocker.reset()
  }, [blocker, saving])

  useEffect(() => {
    if (!dirty && !saving) return
    const warn = event => {
      if (submitted.current) return
      event.preventDefault()
      event.returnValue = true
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, saving])

  return () => { submitted.current = true }
}
