import { createContext, useContext, useState } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { maskNetworkText } from '@/lib/network-privacy.js'

const preferenceKey = 'streamflow.networkPrivacy'
const Privacy = createContext({ masked: true, toggle: () => {} })

export function NetworkPrivacyProvider({ children }) {
  const [masked, setMasked] = useState(() => {
    try { return localStorage.getItem(preferenceKey) !== 'off' } catch { return true }
  })
  function toggle() {
    setMasked(!masked)
    try { localStorage.setItem(preferenceKey, masked ? 'off' : 'on') } catch { /* session only */ }
  }
  return <Privacy.Provider value={{ masked, toggle }}>{children}</Privacy.Provider>
}

export function PrivacyToggle() {
  const { masked, toggle } = useContext(Privacy)
  const Icon = masked ? EyeOff : Eye
  return <Button type="button" size="icon" variant="ghost" onClick={toggle}
    aria-label="Mask network addresses" title={masked ? 'Show network addresses' : 'Mask network addresses'}
    aria-pressed={masked}><Icon aria-hidden="true" className="h-4 w-4" /></Button>
}

function RevealText({ value, mask, prefix }) {
  const [revealed, setRevealed] = useState(false)
  return <button type="button" className="max-w-full truncate align-bottom text-inherit underline decoration-dotted"
    aria-label={revealed ? 'Hide network value' : 'Reveal network value'} aria-pressed={revealed}
    onBlur={() => setRevealed(false)}
    onClick={event => { event.stopPropagation(); setRevealed(!revealed) }}>
    {revealed ? <>{prefix}{value}</> : mask}
  </button>
}

const unchanged = value => value

export function useNetworkText() {
  return useContext(Privacy).masked ? maskNetworkText : unchanged
}

export function NetworkText({ children, interactive = true, prefix = null }) {
  const { masked } = useContext(Privacy)
  const display = masked ? maskNetworkText(children) : children
  if (children === display || !interactive) return !masked && prefix ? <>{prefix}{display}</> : display
  return <RevealText key={children} value={children} mask={display} prefix={prefix} />
}

function MaskableInput({ value, ...props }) {
  const [editing, setEditing] = useState(false)
  return <div className="flex items-center gap-1">
    {editing ? <Input {...props} value={value} /> :
      <Input id={props.id} readOnly disabled={props.disabled} type="text"
        value={value ? '[hidden endpoint]' : ''} placeholder="Endpoint" />}
    <Button type="button" variant="ghost" size="icon" aria-label={editing ? 'Hide endpoint' : 'Reveal endpoint'}
      aria-pressed={editing} onClick={() => setEditing(!editing)}>
      {editing ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
    </Button>
  </div>
}

export function EndpointInput(props) {
  const { masked } = useContext(Privacy)
  return masked ? <MaskableInput {...props} /> : <Input {...props} />
}
