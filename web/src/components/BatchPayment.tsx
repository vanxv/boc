import type { Invoice } from '@/api/types'
import type { useBatchPayment } from '@/useBatchPayment'
import { eur, PaymentDialog } from './PaymentDialog'
import { Button } from './ui/button'
import { Card } from './ui/card'

const statuses = {
  submitted: 'Submitted — awaiting execution.',
  executed: 'Executed.',
  failed: 'Payment failed.',
  unknown: 'Payment outcome unknown — check in 1bank before retrying.',
  rejected: 'No invoices accepted',
}
const resultTone = {
  executed: 'bg-success-background text-success',
  unknown: 'bg-warning-background text-warning',
  failed: 'bg-danger-background text-danger',
  rejected: 'bg-danger-background text-danger',
  submitted: 'bg-muted',
}
const reasons: Record<string, string> = {
  channel_email_pdf_pay_in_1bank: 'Email PDF invoices must be paid manually in 1bank.',
  unknown_invoice: 'Invoice not found.',
  risk_red: 'Stopped before payment.',
  risk_yellow: 'Supplier details need review.',
  payment_status_pending: 'Payment already pending.',
  payment_status_paid: 'Already paid.',
  payment_status_unknown: 'Payment outcome unknown. Check in 1bank.',
  payment_status_cancelled: 'Cancelled by the owner.',
}

export function BatchPayment({ invoices, batch, disabled }: {
  invoices: Invoice[]; batch: ReturnType<typeof useBatchPayment>; disabled: boolean
}) {
  const { payment, submit } = batch
  const response = payment?.response
  const unpaid = invoices.filter(i => i.risk_level === 'green' && i.payment_status === 'unpaid')
  const eligible = unpaid.filter(i => i.channel === 'jinius' && !payment?.held.includes(i.id))
  const manual = unpaid.filter(i => i.channel === 'email_pdf')
  return <Card className="space-y-3 px-5 py-4 shadow-none">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-xl font-semibold">Batch payment</h2>
      <PaymentDialog invoices={eligible} disabled={disabled || batch.locked} onConfirm={ids => void submit(ids)} />
    </div>
    {payment && <section aria-label="Payment result" className="space-y-2 border-t pt-3 text-sm">
      <p role="status" className={`rounded-sm px-3 py-2 text-base font-semibold ${response ? resultTone[response.status] : batch.sending ? resultTone.submitted : resultTone.unknown}`}>{response ? statuses[response.status] : batch.sending ? 'Sending payment…' : 'Sending — outcome unknown'}</p>
      {batch.pollError && <p>Unable to verify payment status. Checking again automatically.</p>}
      {batch.retry && <Button variant="outline" disabled={disabled || batch.sending} onClick={() => void submit(payment.ids, true)}>Send again</Button>}
      {response && <>
        {response.status !== 'rejected' && <>
          <p>Total <strong>{eur.format(response.total)}</strong></p>
          <ul className="max-w-xl divide-y">{response.recipients.map((item, index) => <li key={index} className="flex justify-between gap-4 py-1"><span>{item.supplier}</span><span className="font-medium tabular-nums">{eur.format(item.amount)}</span></li>)}</ul>
          {response.channel_origin === 'MOCK' && <p className="font-medium">Payment execution simulated</p>}
        </>}
        {!!response.rejected.length && <><h3 className="font-semibold">Not included</h3><ul>{response.rejected.map(item =>
          <li key={item.id}>{invoices.find(i => i.id === item.id)?.invoice_no ?? item.id} · {reasons[item.reason] ?? 'The server declined this invoice.'}</li>)}</ul></>}
      </>}
    </section>}
    {!!manual.length && <details className="border-t pt-2 text-sm"><summary className="w-fit cursor-pointer py-1 font-medium">Manual payments — 1bank ({manual.length})</summary>
      <ul className="mt-1 max-w-xl divide-y">{manual.map(i => <li key={i.id} className="flex justify-between gap-4 py-1"><span>{i.supplier} · {i.invoice_no}</span><span className="tabular-nums">{eur.format(i.amount)}</span></li>)}</ul>
    </details>}
  </Card>
}
