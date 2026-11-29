import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { api } from '@/api/client'
import { ApiError } from '@/api/http'
import type { Invoice, ManualOutcome, Reconciliation } from '@/api/types'
import { formatAmount } from '@/lib/utils'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, DialogTrigger } from './ui/dialog'

export type BankMatch = { origin: Reconciliation['origin']; match: 'matched' | 'ambiguous' }
export type RecordManualPayment = (invoice: Invoice, outcome: ManualOutcome) => Promise<void>

export function bankMatchLabel({ origin, match }: BankMatch) {
  if (origin === 'LIVE') return match === 'matched' ? 'Found in bank statement' : 'Possible match — check in 1bank'
  return match === 'matched' ? `Statement match · ${origin}` : `Possible statement match · ${origin}`
}

function VerifiedDetails({ invoice }: { invoice: Invoice }) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<{ iban: string } | { error: string }>()

  useEffect(() => {
    if (!open) return
    let active = true
    api.getManualDetails(invoice.id, invoice.revision ?? '').then(value => {
      if (active) setResult(value)
    }, error => {
      if (active) setResult({ error: error instanceof ApiError ? error.message : 'Could not load the verified details.' })
    })
    return () => { active = false }
  }, [open, invoice.id, invoice.revision])

  return <Dialog open={open} onOpenChange={next => { setResult(undefined); setOpen(next) }}>
    <DialogTrigger asChild><Button size="sm" variant="outline">Verified details</Button></DialogTrigger>
    {open && <DialogContent>
      <DialogTitle>Verified payment details</DialogTitle>
      <DialogDescription>{invoice.supplier} · {invoice.invoice_no}</DialogDescription>
      {result === undefined ? <p role="status">Loading details…</p>
        : 'error' in result ? <p role="alert">{result.error}</p>
          : <dl className="text-sm"><dt className="font-medium">IBAN</dt><dd className="select-all wrap-anywhere font-mono">{result.iban}</dd></dl>}
    </DialogContent>}
  </Dialog>
}

function RecordPayment({ invoice, disabled, onRecord }: {
  invoice: Invoice; disabled: boolean; onRecord: RecordManualPayment
}) {
  const [open, setOpen] = useState(false)
  function record(outcome: ManualOutcome) {
    setOpen(false)
    void onRecord(invoice, outcome)
  }

  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger asChild><Button size="sm" variant="outline" disabled={disabled}>Record outcome</Button></DialogTrigger>
    <DialogContent>
      <DialogTitle>Record the 1bank payment outcome</DialogTitle>
      <DialogDescription>{invoice.supplier} · {invoice.invoice_no} · {formatAmount(invoice.amount, invoice.currency)}.
        Check 1bank before recording the outcome or sending another transfer.</DialogDescription>
      <DialogFooter className="gap-2 sm:space-x-0">
        {invoice.payment_status !== 'unknown' && <Button variant="outline" disabled={disabled} onClick={() => record('unknown')}>Outcome unknown</Button>}
        <Button disabled={disabled} onClick={() => record('reported')}>Mark paid in 1bank</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}

export function ManualPaymentList({ invoices, matches, disabled, onRecord }: {
  invoices: Invoice[]; matches: ReadonlyMap<string, BankMatch>; disabled: boolean; onRecord: RecordManualPayment
}) {
  if (!invoices.length) return <p className="py-3 text-sm text-muted-foreground">No manual payments to show.</p>
  return <ul className="divide-y border-t text-sm">
    {invoices.map(invoice => {
      const match = matches.get(invoice.id)
      const liveMatch = match?.origin === 'LIVE' ? match.match : undefined
      const unpaid = invoice.payment_status === 'unpaid'
      const unknown = invoice.payment_status === 'unknown'
      const reported = invoice.payment_status === 'reported'
      return <li key={invoice.id} className="grid gap-2 py-3 sm:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <p className="font-semibold">{invoice.supplier}</p>
          <p className="text-muted-foreground">{invoice.invoice_no} · {formatAmount(invoice.amount, invoice.currency)}</p>
          {reported && <p>Marked paid by owner</p>}
          {unknown && liveMatch !== 'matched' && <p className="text-warning">Outcome unknown. Check in 1bank before retrying.</p>}
          {match && <p className={match.match === 'ambiguous' ? 'text-warning' : 'text-muted-foreground'}>{bankMatchLabel(match)}</p>}
          {unpaid && !liveMatch && !invoice.manual_details_available && <p className="text-muted-foreground">Verified bank details unavailable</p>}
        </div>
        <div className="flex flex-wrap items-start gap-2">
          {unpaid && !liveMatch && <>
            {invoice.manual_details_available && !disabled && <VerifiedDetails key={invoice.revision} invoice={invoice} />}
            <Button size="sm" variant="outline" disabled={disabled} onClick={async () => {
              try {
                await navigator.clipboard.writeText(invoice.invoice_no)
                toast.success('Payment reference copied')
              } catch {
                toast.error('Could not copy. Select the invoice number to copy it.')
              }
            }}>Copy reference</Button>
          </>}
          {(unpaid || unknown) && liveMatch !== 'matched' && <RecordPayment invoice={invoice} disabled={disabled} onRecord={onRecord} />}
        </div>
      </li>
    })}
  </ul>
}
