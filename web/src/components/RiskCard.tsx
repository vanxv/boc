import { useState } from 'react'
import type { Invoice } from '@/api/types'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, DialogTrigger } from './ui/dialog'
import { risk } from './PaymentSummary'

export type Decision = 'confirm' | 'cancel'
export interface DecisionControls {
  disabled: boolean
  onDecision: (invoice: Invoice, decision: Decision) => Promise<void>
}

const titles = { red: 'Stopped before payment', yellow: 'Confirm before paying', green: 'Low risk' }
const currency = new Intl.NumberFormat('en-IE', { style: 'currency', currency: 'EUR' })

function DecisionDialog({ invoice, decision, disabled, onDecision }: DecisionControls & { invoice: Invoice; decision: Decision }) {
  const [open, setOpen] = useState(false)
  const confirm = decision === 'confirm'
  const label = confirm ? 'Confirmed by phone' : "Don't pay"

  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger asChild><Button disabled={disabled} variant={confirm ? 'default' : 'outline'}>{label}</Button></DialogTrigger>
    <DialogContent>
      <DialogTitle>{confirm ? 'Confirm supplier details?' : 'Mark this invoice as not to be paid?'}</DialogTitle>
      <DialogDescription>{invoice.supplier} · {invoice.invoice_no}<br />
        {confirm ? 'Verify the bank details by phone using an independently sourced number before confirming.' : 'This cannot be undone.'}
      </DialogDescription>
      <DialogFooter>
        <Button variant="outline" onClick={() => setOpen(false)}>Go back</Button>
        <Button variant={confirm ? 'default' : 'destructive'} disabled={disabled} onClick={() => { setOpen(false); void onDecision(invoice, decision) }}>{confirm ? 'Confirm' : label}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}

export function RiskCard({ invoice, ...controls }: { invoice: Invoice } & DecisionControls) {
  const { icon: Icon, color } = risk[invoice.risk_level]
  return <section aria-label="Invoice risk assessment" className="space-y-3 bg-background px-4 py-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span className={`inline-flex items-center gap-2 rounded-md px-3 py-1.5 font-semibold ${color}`}><Icon size={17} />{titles[invoice.risk_level]}</span>
      <span className="text-sm font-medium text-muted-foreground">Checked by rules</span>
    </div>
    <div><h3 className="text-lg font-semibold">{invoice.supplier} · {invoice.invoice_no}</h3>
      <p className="mt-1 text-muted-foreground">{currency.format(invoice.amount)} · {invoice.channel === 'jinius' ? 'Jinius' : 'Email PDF'} · {invoice.origin} · IBAN {invoice.iban_masked}</p>
      {invoice.credit_notes.length > 0 && <p className="mt-1 text-sm text-muted-foreground">
        Invoice {currency.format(invoice.invoice_total)}
        {invoice.credit_notes.map(note => <span key={note.no}> − credit note {note.no} {currency.format(note.amount)}</span>)}
        {' '}= <strong className="text-foreground">{currency.format(invoice.amount)} to pay</strong></p>}
    </div>
    <p className="max-w-prose text-lg font-medium leading-snug">{invoice.line}</p>
    {invoice.uses_mock && <p><strong className="mr-2 rounded border bg-surface px-2 py-1 text-xs">MOCK</strong>Other clients' data is simulated</p>}
    <div className="max-w-prose border-y py-3 text-base"><h4 className="mb-1 font-semibold">Recommendation</h4>
      <p>{invoice.action}</p></div>
    {invoice.anomalies.length > 0 && <div><h4 className="font-semibold">What we see in the file</h4>
      <ul className="mt-2 list-disc space-y-1 pl-5">{invoice.anomalies.map((item, index) =>
        <li key={`${item.code}-${index}`}>{item.text}{item.detail && <p className="text-muted-foreground">{item.detail}</p>}</li>)}</ul>
    </div>}
    {invoice.risk_level === 'red' && <p className="font-semibold text-danger">Red cannot be cleared here. Verify the supplier details independently.</p>}
    {invoice.payment_status === 'unpaid' && invoice.risk_level !== 'green' && <div className="flex flex-wrap gap-2">
      {invoice.risk_level === 'yellow' && <DecisionDialog {...controls} invoice={invoice} decision="confirm" />}
      <DecisionDialog {...controls} invoice={invoice} decision="cancel" />
    </div>}
  </section>
}
