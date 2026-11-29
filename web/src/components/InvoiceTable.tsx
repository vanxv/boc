import { Fragment, useEffect, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { formatAmount } from '@/lib/utils'
import type { Invoice, PaymentStatus, RiskLevel } from '@/api/types'
import { Card } from './ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from './ui/table'
import { risk } from './PaymentSummary'

import { RiskCard, type DecisionControls } from './RiskCard'


const rank = { red: 0, yellow: 1, green: 2 }
const status: Record<PaymentStatus, string> = {
  unpaid: 'Unpaid', paid: 'Paid', pending: 'Pending', cancelled: 'Not paying (cancelled by owner)',
  unknown: 'Outcome unknown — check in 1bank before retrying',
}
const finished = (i: Invoice) => i.payment_status === 'paid' || i.payment_status === 'cancelled'

export function InvoiceTable({ invoices, uncertainIds, simulated, ...controls }: { invoices: Invoice[]; uncertainIds: string[]; simulated: boolean } & DecisionControls) {
  const [filter, setFilter] = useState<RiskLevel | 'all'>('all')
  const [selectedId, select] = useState<string>()
  const counts: Record<RiskLevel | 'all', number> = { all: invoices.length, red: 0, yellow: 0, green: 0 }
  for (const invoice of invoices) counts[invoice.risk_level]++
  const rows = invoices.filter(i => filter === 'all' || i.risk_level === filter)
    .sort((a, b) => Number(finished(a)) - Number(finished(b)) || rank[a.risk_level] - rank[b.risk_level])
  const selected = rows.find(i => i.id === selectedId)

  useEffect(() => {
    if (!selected) select(undefined)
  }, [selected])

  const statusText = (invoice: Invoice) => {
    if (uncertainIds.includes(invoice.id)) return 'Sending — outcome unknown'
    const simulatedPayment = invoice.execution_origin === 'MOCK' || (simulated && invoice.execution_origin === undefined)
    const prefix = simulatedPayment && ['paid', 'pending', 'unknown'].includes(invoice.payment_status) ? 'Simulated · ' : ''
    return prefix + status[invoice.payment_status]
  }

  return <Card className="min-w-0 overflow-hidden shadow-none">
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3">
      <h2 className="text-xl font-semibold">Supplier invoices</h2>
      <div role="group" aria-label="Filter invoices by risk" className="flex flex-wrap gap-1">
        {(['all', 'red', 'yellow', 'green'] as const).map(level =>
          <button key={level} aria-pressed={filter === level} onClick={() => setFilter(level)}
            className="group inline-flex cursor-pointer items-center gap-1.5 rounded-md px-3 py-2 text-sm font-medium text-muted-foreground hover:bg-muted aria-pressed:bg-primary aria-pressed:text-white">
            {level === 'all' ? 'All invoices' : risk[level].label}
            <span className="inline-flex min-w-5 justify-center text-sm leading-5 tabular-nums">
              {counts[level]}
            </span>
          </button>)}
      </div>
    </div>
    {/* Phones: one card per invoice instead of a seven-column table */}
    <ul className="divide-y border-t md:hidden">{rows.map(i => {
      const open = selectedId === i.id
      return <li key={i.id} className={finished(i) ? 'bg-background text-muted-foreground' : ''}>
        <button aria-expanded={open} aria-label={`View invoice ${i.invoice_no}`}
          onClick={() => select(current => current === i.id ? undefined : i.id)}
          className={`flex w-full cursor-pointer items-start gap-3 px-4 py-3 text-left ${open ? 'bg-muted' : ''}`}>
          <span className="min-w-0 flex-1">
            <strong className="block font-semibold text-foreground">{i.supplier}</strong>
            <span className="block text-sm text-muted-foreground">{i.invoice_no} · {i.channel === 'jinius' ? 'Jinius' : 'Email PDF'} · {i.origin}</span>
            <span className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
              <span className={`whitespace-nowrap rounded-md px-2 py-0.5 font-medium ${risk[i.risk_level].color}`}>{risk[i.risk_level].label}</span>
              <span className={i.payment_status === 'unknown' ? 'text-warning' : ''}>{statusText(i)}</span>
            </span>
          </span>
          <span className="flex shrink-0 items-center gap-1 font-semibold tabular-nums text-foreground">
            {formatAmount(i.amount, i.currency)}
            {open ? <ChevronUp size={16} className="text-primary" /> : <ChevronDown size={16} className="text-primary" />}
          </span>
        </button>
        {open && <RiskCard invoice={i} {...controls} />}
      </li>
    })}</ul>
    <Table containerClassName="hidden md:block" className="[&_td]:px-3 [&_td]:py-2 [&_th]:h-10 [&_th]:px-3">
      <TableHeader className="border-y bg-background"><TableRow>
        {['Supplier', 'Channel', 'Origin', 'Amount', 'Risk level', 'Payment status'].map(label =>
          <TableHead key={label} className={label === 'Amount' ? 'text-right' : ''}>{label}</TableHead>)}
        <TableHead><span className="sr-only">Details</span></TableHead>
      </TableRow></TableHeader>
      <TableBody>{rows.map(i => <Fragment key={i.id}><TableRow onClick={() => select(current => current === i.id ? undefined : i.id)}
        data-state={selectedId === i.id ? 'selected' : undefined}
        className={`cursor-pointer ${finished(i) ? 'text-muted-foreground bg-background' : ''}`}>
        <TableCell><strong className="block font-semibold">{i.supplier}</strong><span className="text-sm text-muted-foreground">{i.invoice_no}</span></TableCell>
        <TableCell className="whitespace-nowrap">{i.channel === 'jinius' ? 'Jinius' : 'Email PDF'}</TableCell>
        <TableCell><span className="text-sm font-medium text-muted-foreground">{i.origin}</span></TableCell>
        <TableCell className="text-right font-semibold tabular-nums">{formatAmount(i.amount, i.currency)}</TableCell>
        <TableCell><span className={`whitespace-nowrap rounded-md px-2 py-1 font-medium ${risk[i.risk_level].color}`}>{risk[i.risk_level].label}</span></TableCell>
        <TableCell className={i.payment_status === 'unknown' ? 'text-warning' : ''}>{statusText(i)}</TableCell>
        <TableCell><button aria-label={`View invoice ${i.invoice_no}`} aria-expanded={selectedId === i.id}
          className="grid size-7 cursor-pointer place-items-center rounded-md text-primary hover:bg-muted">{selectedId === i.id ? <ChevronUp size={16} /> : <ChevronDown size={16} />}</button></TableCell>
      </TableRow>
      {selectedId === i.id && <TableRow><TableCell colSpan={7}><RiskCard invoice={i} {...controls} /></TableCell></TableRow>}
      </Fragment>)}</TableBody>
    </Table>
    {!rows.length && <p role="status" className="p-6 text-muted-foreground">{invoices.length ? 'No invoices match this filter.' : 'No invoices for this payment day.'}</p>}
  </Card>
}
