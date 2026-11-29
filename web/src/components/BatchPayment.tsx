import { ChevronDown } from 'lucide-react'
import type { Invoice, Origin } from '@/api/types'
import { formatAmount } from '@/lib/utils'
import type { useBatchPayment } from '@/useBatchPayment'
import { eur, PaymentDialog } from './PaymentDialog'
import { ManualPaymentList, type BankMatch, type RecordManualPayment } from './ManualPayments'
import { Button } from './ui/button'

function queueTotals(invoices: Invoice[]) {
  const totals = new Map<string, number>()
  for (const invoice of invoices) {
    const currency = invoice.currency ?? 'EUR'
    totals.set(currency, (totals.get(currency) ?? 0) + Math.round(invoice.amount * 100))
  }
  return [...totals].map(([currency, cents]) => formatAmount(cents / 100, currency)).join(' · ')
}

function QueueTotal({ invoices }: { invoices: Invoice[] }) {
  return <span className="flex flex-wrap items-baseline gap-x-2 text-sm text-muted-foreground">
    {!!invoices.length && <strong className="font-semibold tabular-nums text-foreground">{queueTotals(invoices)}</strong>}
    <span>{invoices.length} {invoices.length === 1 ? 'invoice' : 'invoices'}</span>
  </span>
}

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

export function BatchPayment({ invoices, matches, batch, disabled, channelOrigin, onRecord }: {
  invoices: Invoice[]; matches: ReadonlyMap<string, BankMatch>; batch: ReturnType<typeof useBatchPayment>
  disabled: boolean; channelOrigin?: Origin; onRecord: RecordManualPayment
}) {
  const { payment, submit } = batch
  const response = payment?.response
  const inFlightIds = payment && (!response || response.status === 'submitted') ? payment.ids : []
  const unpaid = invoices.filter(i =>
    i.risk_level === 'green' && i.payment_status === 'unpaid' &&
    !payment?.held.includes(i.id) && !inFlightIds.includes(i.id))
  const remittanceIssue = (invoice: Invoice) => invoice.remittance_problem ||
    (!(invoice.amount > 0) ? 'invalid_amount' : (invoice.currency ?? 'EUR') !== 'EUR' ? 'unsupported_currency' : null)
  const jinius = unpaid.filter(i => i.channel === 'jinius')
  const eligible = jinius.filter(i => !remittanceIssue(i))
  const unavailable = jinius.filter(i => remittanceIssue(i))
  const manual = invoices.filter(i => i.channel === 'email_pdf' && i.amount > 0 &&
    ((i.risk_level === 'green' && i.payment_status === 'unpaid') || i.payment_status === 'reported' || i.payment_status === 'unknown'))
  const manualReady = manual.filter(i => i.payment_status === 'unpaid' && matches.get(i.id)?.origin !== 'LIVE')
  const queueRow = 'grid grid-cols-[5.5rem_minmax(0,1fr)_auto] items-center gap-x-2 py-1.5 sm:grid-cols-[8rem_minmax(0,13rem)_auto] sm:justify-start sm:gap-x-4'
  return <section aria-label="Payment queue" className="divide-y border-b">
    <div>
      <div className={queueRow}>
        <p className="text-sm font-semibold">Jinius</p>
        <QueueTotal invoices={eligible} />
        <div className="flex flex-col items-start gap-x-2 sm:flex-row sm:flex-wrap sm:items-center">
          <PaymentDialog channelOrigin={channelOrigin} invoices={eligible.slice(0, 100)} disabled={disabled || batch.locked} onConfirm={reviewed =>
            void submit(reviewed.map(i => i.id), false, Object.fromEntries(reviewed.map(i => [i.id, i.revision ?? ''])))} />
          {channelOrigin === 'MOCK' && <span className="text-xs text-muted-foreground">Simulated</span>}
        </div>
      </div>
      {eligible.length > 100 && <p className="text-sm">Review up to 100 invoices per instruction. Remaining invoices stay in the queue.</p>}
      {!!unavailable.length && <ul className="space-y-1 text-sm text-muted-foreground">{unavailable.map(i =>
          <li key={i.id}>{i.invoice_no} · {reasons[remittanceIssue(i) ?? ''] ?? 'Unavailable for remittance'}</li>)}</ul>}
    </div>
    <details className="group">
      <summary className={queueRow + ' min-h-11 cursor-pointer list-none [&::-webkit-details-marker]:hidden'}>
        <span className="text-sm font-semibold">Manual in 1bank</span>
        <QueueTotal invoices={manualReady} />
        <span className="inline-flex items-center gap-1 text-sm font-medium text-primary group-hover:underline">
          <span className="group-open:hidden">Open list</span><span className="hidden group-open:inline">Close list</span>
          <ChevronDown size={14} aria-hidden="true" className="group-open:rotate-180" />
        </span>
      </summary>
      <ManualPaymentList invoices={manual} matches={matches} disabled={disabled || batch.resetPending} onRecord={onRecord} />
    </details>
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
  </section>
}
