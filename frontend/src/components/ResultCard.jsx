import { useId } from 'react'
import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils.js'

export function ResultCard({ title, status, reason, actions, summary = 'Details', children,
  className, id, open, ...props }) {
  const heading = useId()
  const label = useId()
  return <article id={id} tabIndex={id ? -1 : undefined} aria-labelledby={heading}
    className={cn('min-w-0 space-y-2 rounded-xl border bg-card p-3 text-sm text-card-foreground wrap-anywhere scroll-mt-32 focus-visible:ring-2 focus-visible:ring-ring', className)}
    {...props}>
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
      <div id={heading} className="min-w-0 flex-1 basis-36 font-semibold">{title}</div>
      {status != null && <div className="flex min-w-0 max-w-full flex-wrap items-center gap-1 text-xs font-medium">{status}</div>}
    </div>
    {reason != null && <div className="min-w-0 text-muted-foreground">{reason}</div>}
    {actions && <div className="flex flex-wrap items-center gap-2 [&_button]:min-h-11 [&_a]:min-h-11">{actions}</div>}
    {children && <details open={open} className="group/result min-w-0 border-t">
      <summary aria-labelledby={label + ' ' + heading}
        className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 rounded-md text-sm font-medium hover:underline focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
        <span id={label}>{summary}</span>
        <ChevronDown aria-hidden="true" className="size-4 shrink-0 group-open/result:rotate-180" />
      </summary>
      <div className="min-w-0 space-y-2 pb-1">{children}</div>
    </details>}
  </article>
}
