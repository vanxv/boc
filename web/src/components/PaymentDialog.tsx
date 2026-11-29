import { useState } from 'react'
import type { Invoice, Origin } from '@/api/types'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, DialogTrigger } from './ui/dialog'

export const eur = new Intl.NumberFormat('en-IE', { style: 'currency', currency: 'EUR' })

export function PaymentDialog({ invoices, disabled, onConfirm, channelOrigin }: {
  invoices: Invoice[]; disabled: boolean; channelOrigin?: Origin; onConfirm: (reviewed: Invoice[]) => void
}) {
  const [review, setReview] = useState<Invoice[] | null>(null)
  const reviewed = review ?? invoices
  const changed = review !== null && (review.length !== invoices.length || review.some(item =>
    !invoices.some(current => current.id === item.id && current.revision === item.revision && current.amount === item.amount && current.supplier === item.supplier && current.iban_masked === item.iban_masked)))
  const recipients = new Map<string, number>()
  let total = 0
  for (const invoice of reviewed) {
    const cents = Math.round(invoice.amount * 100)
    recipients.set(invoice.supplier, (recipients.get(invoice.supplier) ?? 0) + cents)
    total += cents
  }
  const unavailable = disabled || !invoices.length
  return <Dialog open={review !== null} onOpenChange={open => setReview(open ? invoices : null)}>
    <DialogTrigger asChild><Button size="sm" disabled={unavailable} aria-label={`Review ${invoices.length} ${invoices.length === 1 ? 'payment' : 'payments'} through Jinius`}>Review</Button></DialogTrigger>
    <DialogContent className="max-h-[90vh] overflow-auto">
      <DialogTitle>Confirm batch payment</DialogTitle>
      <DialogDescription>{channelOrigin === 'MOCK' ? 'Simulated Jinius Remittance. No funds will move.' : 'Submit a payment instruction and track its execution status.'}</DialogDescription>
      <div className="rounded-lg border bg-background p-4">
        <p className="text-sm text-muted-foreground">Payment total</p>
        <strong className="block text-3xl tabular-nums">{eur.format(total / 100)}</strong>
        <p className="mt-1 text-sm">{reviewed.length} {reviewed.length === 1 ? 'invoice' : 'invoices'} · {recipients.size} {recipients.size === 1 ? 'recipient' : 'recipients'}</p>
      </div>
      <h3 className="font-semibold">Recipients</h3>
      <ul className="divide-y">{[...recipients].map(([supplier, cents]) => <li key={supplier} className="flex justify-between gap-3 py-2">{supplier}<strong>{eur.format(cents / 100)}</strong></li>)}</ul>
      <p className="text-sm text-muted-foreground">Invoices under review or stopped before payment are excluded.</p>
      {changed && <p role="alert">Invoice details changed. Reopen the dialog to review the updated batch.</p>}
      <DialogFooter><Button variant="outline" onClick={() => setReview(null)}>Cancel</Button>
        <Button disabled={unavailable || changed} onClick={() => { setReview(null); onConfirm(reviewed) }}>Confirm payment</Button></DialogFooter>
    </DialogContent>
  </Dialog>
}
