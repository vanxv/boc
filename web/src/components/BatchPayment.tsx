import type { Invoice, Origin } from '@/api/types'
import type { useBatchPayment } from '@/useBatchPayment'
import { eur, PaymentDialog } from './PaymentDialog'
import { Button } from './ui/button'
import { Card } from './ui/card'

const statuses = {
  submitted: 'Submitted — awaiting execution.',
  executed: 'Executed.',
  partial: 'Partly paid — see the invoice statuses.',
  failed: 'Not paid — Jinius reports the payment failed. The invoices can be paid again.',
  unknown: 'Payment outcome unknown — check in 1bank before retrying.',
  rejected: 'No invoices accepted',
}
// Where the batch is in Jinius Remittance while it is submitted
const stages: Record<string, string> = {
  Processing: 'Jinius is checking the payment file…',
  ValidationSuccessful: 'Jinius accepted the payment file…',
  Submitted: 'Jinius initiated the payments…',
  PendingApproval: 'Waiting for your approval in 1bank.',
}
const resultTone = {
  executed: 'bg-success-background text-success',
  partial: 'bg-warning-background text-warning',
  unknown: 'bg-warning-background text-warning',
  failed: 'bg-danger-background text-danger',
  rejected: 'bg-danger-background text-danger',
  submitted: 'bg-muted',
}
const reasons: Record<string, string> = {
  channel_email_pdf_pay_in_1bank: 'Email PDF invoices must be paid manually in 1bank.',
  invalid_amount: 'The amount must be greater than zero.',
  unsupported_currency: 'Remittance supports EUR only.',
  invoice_changed: 'The invoice changed after review. Review the updated details.',
  synthetic_invoice: 'Only invoices retrieved from Jinius can enter a live instruction.',
  unknown_invoice: 'Invoice not found.',
  risk_red: 'Stopped before payment.',
  risk_yellow: 'Supplier details need review.',
  payment_status_pending: 'Payment already pending.',
  payment_status_paid: 'Already paid.',
  payment_status_unknown: 'Payment outcome unknown. Check in 1bank.',
  payment_status_cancelled: 'Cancelled by the owner.',
  supplier_tax_ids_missing: 'Jinius needs two of the supplier tax ids (TIN, VAT, registration number).',
  supplier_email_missing: 'Jinius needs the supplier email to send the remittance advice.',
  debtor_account_missing: 'No Bank of Cyprus account set up to pay from.',
  duplicate_document_in_flight: 'The same invoice is already being paid.',
}

export function BatchPayment({ invoices, batch, disabled, channelOrigin }: {
  invoices: Invoice[]; batch: ReturnType<typeof useBatchPayment>; disabled: boolean; channelOrigin?: Origin
}) {
  const { payment, submit } = batch
  const response = payment?.response
  const unpaid = invoices.filter(i => i.risk_level === 'green' && i.payment_status === 'unpaid')
  const eligible = unpaid.filter(i => i.channel === 'jinius' && !i.remittance_problem && (i.currency ?? 'EUR') === 'EUR' && i.amount > 0 && !payment?.held.includes(i.id))
  const manual = unpaid.filter(i => i.channel === 'email_pdf')
  return <Card className="space-y-3 px-5 py-4 shadow-none">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-xl font-semibold">Batch payment</h2>
      <PaymentDialog channelOrigin={channelOrigin} invoices={eligible.slice(0, 100)} disabled={disabled || batch.locked} onConfirm={reviewed =>
        void submit(reviewed.map(i => i.id), false, Object.fromEntries(reviewed.map(i => [i.id, i.revision ?? ''])))} />
    </div>
    {eligible.length > 100 && <p className="text-sm">Review up to 100 invoices per instruction. Remaining invoices stay in the queue.</p>}
    {unpaid.some(i => i.remittance_problem) && <ul className="text-sm">{unpaid.filter(i => i.remittance_problem).map(i =>
      <li key={i.id}>{i.invoice_no} · {reasons[i.remittance_problem!] ?? 'Unavailable for remittance'}</li>)}</ul>}
    {payment && <section aria-label="Payment result" className="space-y-2 border-t pt-3 text-sm">
      <p role="status" className={`rounded-sm px-3 py-2 text-base font-semibold ${response ? resultTone[response.status] : batch.sending ? resultTone.submitted : resultTone.unknown}`}>{response?.channel_origin === 'MOCK' && 'Simulation · '}{response ? (response.status === 'submitted' && response.jinius_status && stages[response.jinius_status]) || statuses[response.status] : batch.sending ? 'Sending payment…' : 'Sending — outcome unknown'}</p>
      {!!response?.jinius_errors?.length && <p className="text-danger">Jinius: {response.jinius_errors.join('; ')}</p>}
      {batch.pollError && <p>Unable to verify payment status. Checking again automatically.</p>}
      {batch.retry && <Button variant="outline" disabled={disabled || batch.sending} onClick={() => void submit(payment.ids, true)}>Send again</Button>}
      {response && <>
        {response.status !== 'rejected' && <>
          <p>Instruction total <strong>{eur.format(response.total)}</strong></p>
          <ul className="max-w-xl divide-y">{response.recipients.map((item, index) => <li key={index} className="flex justify-between gap-4 py-1"><span>{item.supplier}</span><span className="font-medium tabular-nums">{eur.format(item.amount)}</span></li>)}</ul>
          {response.channel_origin === 'MOCK' && <p className="font-medium">Payment execution simulated</p>}
          {response.channel_origin === 'LIVE' && <p className="font-medium">Sent to Jinius Remittance (integration environment)</p>}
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
