import { lazy, Suspense, useState } from 'react'
import { ArrowUpRight } from 'lucide-react'
import { Dialog, DialogTrigger, DialogContent, DialogTitle, DialogDescription } from '@/components/ui/dialog.jsx'
import { cn } from '@/lib/utils.js'

const Details = lazy(() => import('./ChannelDetails.jsx'))

export function ChannelDetailsLink({ channelId, runId, children, className }) {
  const [open, setOpen] = useState(false)
  if (!Number.isSafeInteger(Number(channelId)) || Number(channelId) < 1) return children ?? null
  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger asChild>
      <button type="button" className={cn('inline-flex min-w-0 max-w-full cursor-pointer items-center gap-1 text-left underline decoration-muted-foreground/50 underline-offset-4 hover:text-primary focus-visible:ring-2 rounded-sm', className)}
        onClick={event => event.stopPropagation()}>
        <span className="min-w-0 wrap-anywhere">{children || 'View channel'}</span>
        <ArrowUpRight aria-hidden="true" className="size-3.5 shrink-0" />
      </button>
    </DialogTrigger>
    {open && <DialogContent className="block max-h-[92dvh] w-[96vw] max-w-4xl space-y-3 overflow-y-auto p-4 sm:p-6"
      onClick={event => event.stopPropagation()}>
      <DialogTitle className="pr-6">Channel details · #{channelId}</DialogTitle>
      <DialogDescription>Current assignments and saved check results</DialogDescription>
      <Suspense fallback={<p role="status">Loading channel…</p>}>
        <Details key={channelId + '/' + runId} channelId={channelId} runId={runId} />
      </Suspense>
    </DialogContent>}
  </Dialog>
}
