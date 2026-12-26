import { useState } from 'react'
import { ChevronLeft, ChevronRight, Loader2, Trash2 } from 'lucide-react'
import { Button, buttonVariants } from '@/components/ui/button.jsx'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger,
} from '@/components/ui/alert-dialog.jsx'

export function ConfirmClear({ label, title, children, disabled, busy, onConfirm }) {
  const Icon = busy ? Loader2 : Trash2
  return <AlertDialog>
    <AlertDialogTrigger asChild>
      <Button type="button" variant="destructive" size="sm" disabled={disabled || busy}
        className="max-md:min-h-11" aria-busy={busy}>
        <Icon aria-hidden="true" className={busy ? 'animate-spin' : undefined} />{label}
      </Button>
    </AlertDialogTrigger>
    <AlertDialogContent className="max-h-[90dvh] w-[calc(100%-2rem)] overflow-y-auto rounded-lg">
      <AlertDialogHeader>
        <AlertDialogTitle>{title}</AlertDialogTitle>
        <AlertDialogDescription>{children}</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter className="gap-2">
        <AlertDialogCancel className="mt-0 min-h-11">Cancel</AlertDialogCancel>
        <AlertDialogAction className={buttonVariants({ variant: 'destructive', className: 'min-h-11' })}
          disabled={disabled || busy} onClick={onConfirm}>{label}</AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
}

export function CheckerPages({ label, page, pages, total, onPage, busy }) {
  if (pages <= 1) return null
  const start = Math.max(1, Math.min(page - 2, pages - 4))
  const numbers = Array.from({ length: Math.min(5, pages) }, (_, index) => start + index)
  return <nav className="space-y-1 text-center" aria-label={label}>
    <p className="text-sm text-muted-foreground" role="status">Page {page} of {pages} · {total} total</p>
    <div className="flex flex-wrap items-center justify-center gap-1">
      <Button type="button" variant="outline" size="sm" className="min-h-11 px-2"
        disabled={busy || page <= 1} onClick={() => onPage(page - 1)}>
        <ChevronLeft aria-hidden="true" />Previous
      </Button>
      {numbers.map(number => <Button key={number} type="button"
        variant={number === page ? 'outline' : 'ghost'} size="icon" className="hidden md:inline-flex"
        disabled={busy} aria-label={`Page ${number}`} aria-current={number === page ? 'page' : undefined}
        onClick={() => onPage(number)}>{number}</Button>)}
      <Button type="button" variant="outline" size="sm" className="min-h-11 px-2"
        disabled={busy || page >= pages} onClick={() => onPage(page + 1)}>
        Next<ChevronRight aria-hidden="true" />
      </Button>
    </div>
  </nav>
}

// Keep live lists bounded without fetching more data or reordering the snapshot.
export function PagedCards({ items, label, size = 12, children }) {
  const [requested, setRequested] = useState(1)
  const pages = Math.ceil(items.length / size)
  const page = Math.min(requested, pages)
  return <div className="space-y-3 md:hidden">
    <CheckerPages label={label} page={page} pages={pages} total={items.length} onPage={setRequested} />
    {items.slice((page - 1) * size, page * size).map(children)}
  </div>
}
