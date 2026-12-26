import { useEffect, useRef, useState } from 'react'
import { Download, Upload } from 'lucide-react'
import { Button } from '@/components/ui/button.jsx'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog.jsx'
import { Input } from '@/components/ui/input.jsx'
import { toast } from '@/hooks/use-toast.js'
import { regexAPI } from '@/services/api.js'
import { RegexReview } from './RegexReview.jsx'

const modes = {
  merge: ['Merge', 'Replace the rules of listed channels. Keep other channels and global settings.'],
  replace: ['Replace all', 'Delete channel configurations missing from the file. Apply included global settings.'],
}

export function importPayload(source, review, confirmed, replace) {
  if (!review?.token || !source || source.mode !== review.mode ||
    (review.mode === 'replace' && !replace) ||
    review.conflicts.some(item => item.reason === 'unknown' || !confirmed.includes(item.key))) return null
  return {
    ...source, token: review.token, confirmations: confirmed,
    ...(review.mode === 'replace' ? { confirm_replace: review.counts.deleted || 0 } : {}),
  }
}

function ImportDialog({ close, onImported }) {
  const [mode, setMode] = useState('merge')
  const [file, setFile] = useState(null)
  const [source, setSource] = useState(null)
  const [review, setReview] = useState(null)
  const [confirmed, setConfirmed] = useState([])
  const [replace, setReplace] = useState(false)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const request = useRef(null)

  useEffect(() => () => request.current?.abort(), [])

  async function preview(nextFile, nextMode, message = '') {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setFile(nextFile)
    setMode(nextMode)
    setSource(null)
    setReview(null)
    setError('')
    setNotice(message)
    setConfirmed([])
    setReplace(false)
    setBusy('')
    if (!nextFile) return
    if (!nextFile.size || nextFile.size > 8 * 1024 * 1024) {
      setError('Choose a nonempty JSON file up to 8 MiB.')
      return
    }
    setBusy('preview')
    try {
      // Preserve duplicate JSON keys for server-side validation.
      const document = new TextDecoder('utf-8', { fatal: true }).decode(await nextFile.arrayBuffer())
      if (controller.signal.aborted) return
      const input = { document, mode: nextMode }
      const { data } = await regexAPI.previewImport(input, controller.signal)
      if (!controller.signal.aborted) {
        setSource(input)
        setReview(data)
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(e.response?.data?.error || 'Could not preview the file. Check UTF-8 encoding and connectivity.')
    } finally {
      if (!controller.signal.aborted) setBusy('')
    }
  }

  const payload = importPayload(source, review, confirmed, replace)
  async function apply() {
    if (!payload || busy) return
    setBusy('apply')
    setError('')
    setNotice('')
    try {
      const { data } = await regexAPI.applyImport(payload)
      toast({ title: 'Regex import complete', description: 'Reviewed ' + data.pattern_count + ' channel configurations.' })
      close()
      onImported()
    } catch (e) {
      if (e.response?.data?.code === 'stale_preview') {
        await preview(file, mode, 'Data changed. Nothing was imported. Review the refreshed preview and confirm again.')
        return
      }
      setError(e.response?.data?.error || 'Could not confirm the result. Refresh the preview to check the saved rules.')
      setReview(null)
      setBusy('')
    }
  }

  const applying = busy === 'apply'
  return <Dialog open onOpenChange={open => { if (!open && !applying) close() }}>
    <DialogContent className="flex max-h-[92dvh] w-[96vw] max-w-3xl flex-col gap-3 p-4 sm:p-6">
      <DialogHeader className="pr-6">
        <DialogTitle>Import Regex</DialogTitle>
        <DialogDescription>Review the whole file against live Dispatcharr IDs. Channel and stream assignments stay untouched.</DialogDescription>
      </DialogHeader>
      <fieldset disabled={applying} className="min-w-0 space-y-4 overflow-y-auto p-1" aria-busy={!!busy}>
        <label className="block space-y-1 text-sm font-medium">
          <span>Regex JSON file</span>
          <Input type="file" accept=".json,application/json" onChange={event => preview(event.target.files[0], mode)} />
        </label>
        <fieldset className="grid gap-2 sm:grid-cols-2">
          <legend className="sr-only">Import mode</legend>
          {Object.entries(modes).map(([id, [label, detail]]) => <label key={id}
            className={'flex cursor-pointer items-start gap-2 rounded-md border p-3 text-sm ' + (id === mode ? 'border-primary bg-muted/50' : '')}>
            <input type="radio" name="regex-mode" value={id} className="mt-0.5 size-4 shrink-0"
              checked={id === mode} onChange={() => preview(file, id)} />
            <span><strong className="block">{label}</strong>{detail}</span>
          </label>)}
        </fieldset>
        {notice && <p role="status" className="text-sm font-medium">{notice}</p>}
        {busy && <p role="status" className="text-sm">{applying ? 'Verifying and saving…' : 'Checking file and Dispatcharr inventory…'}</p>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {review && <RegexReview review={review} confirmed={confirmed} onConfirm={setConfirmed}
          replace={replace} onReplace={setReplace} />}
      </fieldset>
      <DialogFooter className="flex-wrap gap-2 border-t pt-3">
        <Button type="button" variant="outline" disabled={applying} onClick={close}>Cancel</Button>
        <Button type="button" variant="secondary" disabled={!file || !!busy} onClick={() => preview(file, mode)}>Refresh preview</Button>
        <Button type="button" variant={mode === 'replace' ? 'destructive' : 'default'}
          disabled={!payload || !!busy} onClick={apply}>{mode === 'replace' ? 'Replace all' : 'Apply merge'}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}

export function RegexTransfer({ onImported }) {
  const [open, setOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  async function download() {
    setExporting(true)
    try {
      const { data } = await regexAPI.exportWithIdentity()
      if (!Object.keys(data.patterns).length) {
        toast({ title: 'No channel regex configurations to export' })
        return
      }
      const json = JSON.stringify(data, null, 2) + '\n'
      const url = URL.createObjectURL(new Blob([json], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = 'channel_regex_patterns_' + new Date().toISOString().slice(0, 10) + '.json'
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (e) {
      toast({ title: 'Export failed', description: e.response?.data?.error || 'Could not download the file.', variant: 'destructive' })
    } finally {
      setExporting(false)
    }
  }
  return <>
    <Button type="button" variant="outline" size="sm" onClick={download} disabled={exporting} className="min-h-11 sm:min-h-0">
      <Download aria-hidden="true" className="size-4" /> {exporting ? 'Checking inventory…' : 'Export Regex'}
    </Button>
    <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)} className="min-h-11 sm:min-h-0">
      <Upload aria-hidden="true" className="size-4" /> Import Regex
    </Button>
    {open && <ImportDialog close={() => setOpen(false)} onImported={onImported} />}
  </>
}
