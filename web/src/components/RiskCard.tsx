import { useState } from 'react'
import { CircleCheck, CirclePause, FileText, OctagonAlert } from 'lucide-react'
import { formatAmount } from '@/lib/utils'
import type { Invoice } from '@/api/types'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, DialogTrigger } from './ui/dialog'

export const risk = {
  green: { label: 'Low risk', color: 'bg-success-background text-success', ink: 'text-success', icon: CircleCheck },
  yellow: { label: 'Needs review', color: 'bg-warning-background text-warning', ink: 'text-warning', icon: CirclePause },
  red: { label: 'Stopped', color: 'bg-danger-background text-danger', ink: 'text-danger', icon: OctagonAlert },
} as const

export type Decision = 'confirm' | 'cancel'
export interface DecisionControls {
  disabled: boolean
  onDecision: (invoice: Invoice, decision: Decision) => Promise<void>
}

const titles = { red: 'Stopped before payment', yellow: 'Confirm before paying', green: 'Low risk' }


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
      <p className="mt-1 text-muted-foreground">{formatAmount(invoice.amount, invoice.currency)} · {invoice.channel === 'jinius' ? 'Jinius' : 'Email PDF'} · {invoice.origin} · IBAN {invoice.iban_masked || 'unavailable'}{invoice.iban_source === 'supplier_record' && ' (verified supplier record)'}</p>
    </div>
    <p className="max-w-prose text-lg font-medium leading-snug">{invoice.line}</p>
    {invoice.uses_mock && <p><strong className="mr-2 rounded border bg-surface px-2 py-1 text-xs">MOCK</strong>Other clients' data is simulated</p>}
    <div className="max-w-prose border-y py-3 text-base"><h4 className="mb-1 font-semibold">Recommendation</h4>
      <p>{invoice.action}</p>
    </div>
    {invoice.pdf_url && <Button asChild size="sm" variant="outline">
      <a href={invoice.pdf_url} target="_blank" rel="noopener noreferrer"><FileText aria-hidden="true" />Open the invoice PDF</a>
    </Button>}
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
