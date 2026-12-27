import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Bell, CircleCheck, CircleStop, CircleX, TriangleAlert } from 'lucide-react'
import { cn } from '@/lib/utils.js'
import { markRead, notificationItems, readKey, readMarkers } from '@/lib/notifications.js'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog.jsx'
import { Button } from '@/components/ui/button.jsx'

export function useNotifications(feed) {
  const opener = useRef(null)
  const [open, setOpen] = useState(false)
  const [read, setRead] = useState(readMarkers)
  useEffect(() => {
    function refresh(event) {
      if (event.key === readKey || event.key === null) setRead(readMarkers())
    }
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [])

  const items = notificationItems(feed).map(item => ({ ...item, read: !item.warning || read.includes(item.key) }))
  const warnings = items.filter(item => item.warning)
  return {
    items, open, setOpen, opener, loading: !feed,
    unavailable: Boolean(feed) && !Array.isArray(feed.runs),
    stale: feed?.stale,
    unread: warnings.filter(item => !item.read).length,
    mark: keys => setRead(markRead(read, keys, warnings.map(item => item.key))),
  }
}

export function NotificationBell({ center, compact }) {
  const { opener, open, setOpen, unread } = center
  const label = 'Notifications, ' + unread + ' unread'
  return <Button type="button" variant="ghost" title={label} aria-label={label}
    aria-haspopup="dialog" aria-expanded={open}
    onClick={event => {
      opener.current = event.currentTarget
      setOpen(true)
    }}
    className={cn('relative h-11 shrink-0', compact ? 'w-11 p-0' : 'mx-3 justify-start px-3')}>
    <Bell aria-hidden="true" />
    {!compact && 'Notifications'}
    {unread > 0 && <span aria-hidden="true" className={cn(
      'min-w-5 rounded-full bg-primary px-1 text-center text-xs font-bold leading-5 text-primary-foreground',
      compact ? 'absolute right-0 top-0' : 'ml-auto',
    )}>{unread}</span>}
  </Button>
}

export function NotificationList({ items, mark, close, navigationDisabled }) {
  return <ul className="divide-y">
    {items.map(item => {
      const unread = item.warning && !item.read
      const [Icon, color] = item.outcome === 'aborted' ? [CircleStop, 'text-muted-foreground']
        : item.outcome === 'failed' ? [CircleX, 'text-destructive']
          : item.warning ? [TriangleAlert, 'text-amber-700 dark:text-amber-300'] : [CircleCheck, 'text-primary']
      const disabled = navigationDisabled && !item.connection
      return <li key={item.key} className="flex items-start gap-3 py-3 text-sm">
        <Icon aria-hidden="true" className={cn('mt-0.5 size-4 shrink-0', color)} />
        <div className="min-w-0 flex-1 wrap-anywhere">
          {unread && <span className="mr-2 inline-block rounded-sm bg-primary px-1.5 text-xs font-semibold text-primary-foreground">Unread</span>}
          <span className="font-medium">{item.title}</span>
          <div className="mt-1 text-xs text-muted-foreground">
            <time dateTime={new Date(item.at).toISOString()}>{new Date(item.at).toLocaleString()}</time>
            {item.repeats > 1 && ' · Observed ' + item.repeats + ' times'}
          </div>
          <div className="flex flex-wrap items-center gap-x-4">
            {disabled ? <span className="py-2 text-xs">Available after startup</span> :
              <Link to={item.to} aria-label={item.action + ' — ' + item.title}
                className="inline-flex min-h-11 items-center rounded-sm font-medium underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-ring"
                onClick={() => {
                  if (unread) mark([item.key])
                  close()
                }}>{item.action}</Link>}
            {unread && <Button variant="ghost" type="button" className="h-11 px-1 text-xs"
              aria-label={'Mark as read — ' + item.title} onClick={() => mark([item.key])}>Mark as read</Button>}
          </div>
        </div>
      </li>
    })}
  </ul>
}

export function NotificationDialog({ center, navigationDisabled }) {
  const { open, setOpen, opener, items, mark, unread, loading, unavailable, stale } = center
  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogContent className="flex max-h-[90dvh] w-[calc(100%-1rem)] flex-col gap-2 rounded-xl p-4 sm:p-6 [&>button:last-child]:-m-3 [&>button:last-child]:p-3.5"
      onCloseAutoFocus={event => {
        event.preventDefault()
        if (opener.current?.getClientRects().length) opener.current.focus()
      }}>
      <DialogTitle className="pr-10">Notifications</DialogTitle>
      <DialogDescription>Only unread warnings and failures count toward the badge. Completed and stopped checks stay in history. Warning history resets on restart.</DialogDescription>
      <div className="flex flex-wrap items-center justify-between gap-1">
        <span className="text-sm font-medium" role="status">{unread} unread</span>
        <Button type="button" variant="outline" className="h-11" disabled={!unread}
          onClick={() => mark(items.filter(item => item.warning && !item.read).map(item => item.key))}>Mark all as read</Button>
      </div>
      {stale ? <p role="status" className="text-sm">Updates unavailable. Retrying automatically.</p>
        : unavailable && <p role="status" className="text-sm">Check history unavailable. Retrying automatically.</p>}
      {loading ? <p role="status">Loading notifications…</p> :
        items.length ? <div className="min-h-0 overflow-y-auto overscroll-contain border-t px-1">
          <NotificationList items={items} navigationDisabled={navigationDisabled} mark={mark} close={() => setOpen(false)} />
        </div> : !unavailable && !stale && <p className="py-6 text-center text-sm text-muted-foreground">No recent notifications</p>}
    </DialogContent>
  </Dialog>
}
