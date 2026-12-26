import { useSyncExternalStore } from 'react'

const wide = '(min-width: 48rem)'

function subscribe(onChange) {
  const query = globalThis.window?.matchMedia?.(wide)
  query?.addEventListener?.('change', onChange)
  return () => query?.removeEventListener?.('change', onChange)
}

const compact = () => globalThis.window?.matchMedia?.(wide)?.matches === false

// Render a single layout. Large reports can contain hundreds of channel links.
export function useCompactView() {
  return useSyncExternalStore(subscribe, compact, () => false)
}
