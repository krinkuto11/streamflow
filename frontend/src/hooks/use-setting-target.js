import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'

export function usePageSettingTarget(ready = true) {
  const { hash } = useLocation()
  useSettingTarget(hash.slice(1), ready)
}

// Wait for the owning panel to load, then reveal any collapsed ancestors.
// Links never toggle a setting or put a form into edit mode.
export function useSettingTarget(id, ready = true, fallback = null) {
  const { key } = useLocation()
  useEffect(() => {
    if (!ready || !id) return
    const frame = requestAnimationFrame(() => {
      const field = document.getElementById(id) || (fallback && document.getElementById(fallback))
      if (!field) return
      for (let parent = field.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === 'DETAILS') parent.open = true
      }
      field.scrollIntoView({ block: 'center', inline: 'nearest' })
      field.focus({ preventScroll: true })
      const marker = field.animate?.(
        [{ outline: '3px solid currentColor', outlineOffset: '4px' }, { outline: '3px solid transparent', outlineOffset: '4px' }],
        { duration: 3000, easing: 'ease-in' }
      )
      if (marker && window.matchMedia('(prefers-reduced-motion: reduce)').matches) marker.finish()
    })
    return () => cancelAnimationFrame(frame)
  }, [id, ready, fallback, key])
}
