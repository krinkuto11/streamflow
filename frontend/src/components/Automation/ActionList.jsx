import { useState } from 'react'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors } from '@dnd-kit/core'
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, GripVertical, Plus, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Switch } from '@/components/ui/switch.jsx'
import {
  actionError, actionTypes, availableSteps, isAlias, maxSteps, newAction, newActionId, phases, triggers,
} from './run-action-steps.js'

function Choice({ label, value, onChange, children }) {
  return <label className="flex min-w-0 flex-col gap-1 text-sm font-medium">{label}
    <select className="h-10 w-full rounded-md border border-input bg-background px-2 text-sm focus-visible:ring-2 focus-visible:ring-ring"
      value={value} onChange={event => onChange(event.target.value)}>{children}</select>
  </label>
}

function Seconds({ label, value, onChange, max = 900 }) {
  return <label className="flex min-w-0 flex-col gap-1 text-sm font-medium">{label}
    <Input type="number" min={1} max={max} step={1} value={value}
      onChange={event => onChange(event.target.value === '' ? '' : event.target.valueAsNumber)} />
  </label>
}

function Targets({ aliases, type, value, onChange }) {
  return <Choice label={type.target + ' alias'} value={value} onChange={onChange}>
    <option value="" disabled>{aliases.length ? 'Select an alias' : 'No aliases configured'}</option>
    {value && !aliases.includes(value) && <option value={value}>{value} (unavailable)</option>}
    {aliases.map(alias => <option value={alias} key={alias}>{alias}</option>)}
  </Choice>
}

function aliasesFor(catalog, type) {
  return (catalog?.[type?.catalog] || []).filter(isAlias)
}

function AddAction({ list, profiles, catalog, add }) {
  const [kind, setKind] = useState('')
  const [target, setTarget] = useState('')
  const [shared, setShared] = useState('')
  const existing = availableSteps(profiles, list)
  const selected = existing.find(row => row.item.id === shared)
  const type = actionTypes[kind]
  const aliases = aliasesFor(catalog, type)
  const reusable = kind === 'reuse'
  const ready = reusable ? Boolean(selected) : type && (!type.catalog || aliases.includes(target))
  if (list.length >= maxSteps) return <p role="status">This list has reached the limit of {maxSteps} steps.</p>
  return <div className="space-y-2">
    <div className="grid items-end gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_auto]">
      <Choice label="Action type" value={kind} onChange={next => { setKind(next); setTarget(''); setShared('') }}>
        <option value="">Select an action</option>
        {Object.entries(actionTypes).map(([id, action]) => <option key={id} value={id}>{action.label}</option>)}
        <option value="reuse" disabled={!existing.length}>Reuse saved action</option>
      </Choice>
      {reusable && <Choice label="Shared action" value={shared} onChange={setShared}>
        <option value="">Choose a saved step</option>
        {existing.map(({ item, phase, profile }) => <option key={item.id} value={item.id}>
          {profile} · {phase} · {actionTypes[item.kind].label} {item.target || ''} · {item.id}
        </option>)}
      </Choice>}
      {type?.catalog && <Targets aliases={aliases} type={type} value={target} onChange={setTarget} />}
      <Button type="button" className="sm:col-start-3" disabled={!ready} onClick={() => {
        add(reusable ? { ...selected.item } : newAction(kind, target))
        setKind('')
        setShared('')
        setTarget('')
      }}><Plus aria-hidden="true" />Add step</Button>
    </div>
    {type?.catalog && !aliases.length && <p className="text-sm text-muted-foreground">
      Ask the operator to configure a {type.target.toLowerCase()} alias in the private settings file.
    </p>}
    {kind === 'webhook' && <p className="text-sm text-muted-foreground">
      Each new webhook gets its own ID and sends independently, even to the same destination.
    </p>}
    {reusable && <p className="text-sm text-muted-foreground">
      Reusing keeps the action ID. Matching steps run once per phase when these profiles run together.
    </p>}
  </div>
}

function ActionRow({ step, index, length, catalog, profiles, profileId, phase, edit, move, remove }) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } =
    useSortable({ id: step.id })
  const type = actionTypes[step.kind]
  const enabled = step.enabled !== false
  const required = step.required !== false
  const error = actionError(step)
  const aliases = aliasesFor(catalog, type)
  const label = phases[phase] + ' step ' + (index + 1)
  const sharing = profiles.filter(profile => String(profile.id) !== String(profileId) &&
    profile.run_actions?.[phase]?.some(row => row.id === step.id))
  return <li ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition, zIndex: isDragging ? 2 : undefined }}
    className="relative min-w-0 space-y-3 rounded-lg border bg-card p-3 wrap-anywhere" aria-label={label}>
    <div className="flex flex-wrap items-center justify-between gap-2 max-md:[&_button]:size-11">
      <div className="flex items-center gap-2">
        <Button type="button" variant="ghost" size="icon" className="touch-none cursor-grab active:cursor-grabbing"
          ref={setActivatorNodeRef} {...attributes} {...listeners} aria-label={'Reorder ' + label}>
          <GripVertical aria-hidden="true" />
        </Button>
        <span className="font-medium">{index + 1}. {type?.label || 'Unknown action'}</span>
      </div>
      <div className="flex gap-1">
        <Button type="button" variant="outline" size="icon" title="Move up" aria-label={'Move ' + label + ' up'}
          disabled={!index} onClick={() => move(index, index - 1)}><ArrowUp aria-hidden="true" /></Button>
        <Button type="button" variant="outline" size="icon" title="Move down" aria-label={'Move ' + label + ' down'}
          disabled={index === length - 1} onClick={() => move(index, index + 1)}><ArrowDown aria-hidden="true" /></Button>
        <Button type="button" variant="ghost" size="icon" className="text-destructive"
          title="Remove step" aria-label={'Remove ' + label} onClick={remove}><Trash2 aria-hidden="true" /></Button>
      </div>
    </div>
    <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
      <label className="flex items-center gap-2">
        <Switch aria-label={'Enable ' + label} checked={enabled} onCheckedChange={enabled => edit({ enabled })} />
        {enabled ? 'Enabled' : 'Disabled'}
      </label>
      <label className="flex items-center gap-2">
        <Switch aria-label={'Require ' + label} checked={required} onCheckedChange={required => edit({ required })} />
        {required ? 'Required' : 'Optional'}
      </label>
    </div>
    <div className="grid items-end gap-3 sm:grid-cols-3">
      <Choice label="Full Check trigger" value={step.when ?? 'both'} onChange={when => edit({ when })}>
        {Object.entries(triggers).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
      </Choice>
      <Seconds label="Timeout (seconds)" value={step.timeout ?? 30} onChange={timeout => edit({ timeout })} />
      {step.kind === 'delay' && <Seconds label="Delay (seconds)" value={step.seconds ?? ''}
        max={step.timeout || 900} onChange={seconds => edit({ seconds })} />}
      {type?.catalog && <Targets type={type} aliases={aliases} value={step.target ?? ''}
        onChange={target => edit({ target })} />}
    </div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {type?.catalog && catalog && !aliases.includes(step.target) && <p role="alert" className="text-sm text-destructive">
      This alias is unavailable. Select a configured alias or remove this step.
    </p>}
    <p className="text-xs text-muted-foreground wrap-anywhere">Action ID · {step.id}</p>
    {!!sharing.length && <div className="space-y-2 text-xs">
      <p>Shared with {sharing.map(item => item.name + ' (#' + item.id + ')').join(', ')}.
        Changes affect only this profile. Shared steps need matching settings to run together.</p>
      <Button type="button" variant="outline" size="sm" onClick={() => edit({ id: newActionId() })}>
        Use independent ID
      </Button>
    </div>}
  </li>
}

export function ActionList({ phase, list, onChange, catalog, profiles, profileId }) {
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 5 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
  )
  const move = (from, to) => {
    if (from >= 0 && to >= 0 && from !== to) onChange(arrayMove(list, from, to))
  }
  return <section className="min-w-0 space-y-4 rounded-lg border bg-muted/20 p-3 sm:p-4" aria-label={phases[phase]}>
    <h3 className="font-semibold">{phases[phase]} ({list.filter(step => step.enabled !== false).length} enabled)</h3>
    <p className="text-sm text-muted-foreground">{phase === 'before'
      ? 'After a Full Check is due, before the first playlist update or match. A failed required step blocks the check.'
      : 'After results are saved. Paused, stopped or failed checks skip this list. Action failures leave results intact.'}</p>
    {!list.length && <p className="text-sm">No actions configured.</p>}
    <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={({ active, over }) => {
      if (over) move(list.findIndex(row => row.id === active.id), list.findIndex(row => row.id === over.id))
    }}>
      <SortableContext items={list.map(item => item.id)} strategy={verticalListSortingStrategy}>
        <ol className="space-y-3">
          {list.map((step, index) => <ActionRow key={step.id} {...{ step, index, catalog, profiles, phase, profileId, move }}
            length={list.length} edit={patch => onChange(list.map(item => item.id === step.id ? { ...item, ...patch } : item))}
            remove={() => onChange(list.filter(item => item.id !== step.id))} />)}
        </ol>
      </SortableContext>
    </DndContext>
    <AddAction {...{ list, profiles, catalog }} add={step => onChange([...list, step])} />
  </section>
}
