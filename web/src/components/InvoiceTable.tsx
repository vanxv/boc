import { Fragment, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { formatAmount } from '@/lib/utils'
import { dueDateFormat, thisWeek } from '@/lib/dueDates'
import type { Invoice, PaymentStatus, RiskLevel } from '@/api/types'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from './ui/table'
import { bankMatchLabel, type BankMatch } from './ManualPayments'
import { risk, RiskCard, type DecisionControls } from './RiskCard'


const rank = { red: 0, yellow: 1, green: 2 }
const status: Record<PaymentStatus, string> = {
  unpaid: 'Unpaid', paid: 'Paid', pending: 'Pending', cancelled: 'Not paying (cancelled by owner)',
  reported: 'Marked paid by owner',
  unknown: 'Outcome unknown — check in 1bank before retrying',
}
const finished = (i: Invoice) => ['paid', 'cancelled', 'reported'].includes(i.payment_status)
const dueFilters = { all: 'All due dates', overdue: 'Overdue', week: 'This week', none: 'No due date' } as const

function DueDate({ date, overdue }: { date: string; overdue: boolean }) {
  return <time dateTime={date} className={overdue ? 'font-medium text-danger' : 'text-muted-foreground'}>
    {overdue && 'Overdue · '}{dueDateFormat.format(new Date(date))}
  </time>
}

function InvoiceLabel({ invoice }: { invoice: Invoice }) {
  const level = risk[invoice.risk_level]
  // The assessment joins findings with semicolons. Keep the lead finding in the row.
  const finding = invoice.original_invoice_id ? 'Duplicate invoice' : invoice.line.split(';', 1)[0]
  return <>
    <strong className="block font-semibold text-foreground">{invoice.supplier}</strong>
    <span className="block text-xs text-muted-foreground">{invoice.invoice_no} · {invoice.channel === 'jinius' ? 'Jinius' : 'Email PDF'}</span>
    {invoice.risk_level !== 'green' && <span className="mt-1 line-clamp-2 text-sm leading-snug">
      <span className={`font-medium ${level.ink}`}>{level.label}</span> · {finding}
    </span>}
  </>
}

const normalizeNumber = (value: string) => value.replace(/[^\p{L}\p{N}]/gu, '')
const actionClass = 'cursor-pointer rounded-sm text-left font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary'

export function InvoiceTable({ invoices, matches, uncertainIds, simulated, ...controls }: {
  invoices: Invoice[]; matches: ReadonlyMap<string, BankMatch>; uncertainIds: string[]; simulated: boolean
} & DecisionControls) {
  const [filter, setFilter] = useState<RiskLevel | 'all'>('all')
  const [dueFilter, setDueFilter] = useState<keyof typeof dueFilters>('all')
  const [search, setSearch] = useState('')
  const [selectedId, select] = useState<string>()
  const table = useRef<HTMLDivElement>(null)
  const { today, end } = thisWeek()
  const settled = (i: Invoice) => {
    const match = matches.get(i.id)
    return finished(i) || (i.channel === 'email_pdf' && match?.origin === 'LIVE' && match.match === 'matched')
  }
  const overdue = (i: Invoice) => !!i.due_date && i.due_date < today && !settled(i)
  const query = search.trim().toLowerCase()
  const invoiceNumberQuery = normalizeNumber(query)
  const filtered = invoices.filter(i => {
    const number = i.invoice_no.toLowerCase()
    if (query && !i.supplier.toLowerCase().includes(query) && !number.includes(query) &&
      !(invoiceNumberQuery && normalizeNumber(number).includes(invoiceNumberQuery))) return false
    if (dueFilter === 'overdue') return overdue(i)
    if (dueFilter === 'week') return !!i.due_date && i.due_date >= today && i.due_date <= end && !settled(i)
    if (dueFilter === 'none') return !i.due_date
    return true
  })
  const counts: Record<RiskLevel | 'all', number> = { all: filtered.length, red: 0, yellow: 0, green: 0 }
  for (const invoice of filtered) counts[invoice.risk_level]++
  const rows = filtered.filter(i => filter === 'all' || i.risk_level === filter)
    .sort((a, b) => Number(settled(a)) - Number(settled(b)) || rank[a.risk_level] - rank[b.risk_level])
  const selected = rows.find(i => i.id === selectedId)

  useEffect(() => {
    if (!selected) select(undefined)
  }, [selected])

  const statusText = (invoice: Invoice) => {
    if (uncertainIds.includes(invoice.id)) return 'Sending — outcome unknown'
    const match = matches.get(invoice.id)
    if (invoice.channel === 'email_pdf' && match?.origin === 'LIVE' &&
        (match.match === 'matched' || invoice.payment_status === 'unpaid')) return bankMatchLabel(match)
    const simulatedPayment = invoice.execution_origin === 'MOCK' || (invoice.channel === 'jinius' && simulated && invoice.execution_origin === undefined)
    const prefix = simulatedPayment && ['paid', 'pending', 'unknown'].includes(invoice.payment_status) ? 'Simulated · ' : ''
    return prefix + status[invoice.payment_status]
  }

  function clearFilters() {
    setFilter('all')
    setDueFilter('all')
    setSearch('')
  }

  function openOriginal(original: string) {
    if (!rows.some(i => i.id === original)) clearFilters()
    select(original)
    window.requestAnimationFrame(() => {
      const trigger = Array.from(table.current?.querySelectorAll<HTMLButtonElement>('button[data-invoice-id]') ?? [])
        .find(button => button.dataset.invoiceId === original && button.getClientRects().length)
      trigger?.focus({ preventScroll: true })
      trigger?.scrollIntoView({ block: 'nearest' })
    })
  }

  function toggleDetails(id: string) {
    select(current => current === id ? undefined : id)
  }

  function nextStep(invoice: Invoice) {
    const { id, original_invoice_id: original } = invoice
    if (settled(invoice) || invoice.payment_status !== 'unpaid' || uncertainIds.includes(id)) {
      return <span className={invoice.payment_status === 'unknown' && !settled(invoice) ? 'text-warning' : 'text-muted-foreground'}>{statusText(invoice)}</span>
    }
    if (original && invoices.some(i => i.id === original)) {
      return <button type="button" className={actionClass} onClick={event => { event.stopPropagation(); openOriginal(original) }}>Open original</button>
    }
    if (invoice.risk_level !== 'green') {
      const open = selectedId === id
      return <button type="button" className={actionClass} aria-expanded={open} onClick={event => {
        event.stopPropagation()
        toggleDetails(id)
      }}>{open ? 'Hide details' : 'Call instructions'}</button>
    }
    return <span className="text-muted-foreground">{statusText(invoice)}</span>
  }

  function detailToggle(invoice: Invoice) {
    const open = selectedId === invoice.id
    return <button type="button" data-invoice-id={invoice.id} aria-label={`View invoice ${invoice.invoice_no}`} aria-expanded={open}
      onClick={event => { event.stopPropagation(); toggleDetails(invoice.id) }}
      className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-sm text-primary hover:bg-muted focus-visible:outline-2 focus-visible:outline-primary md:size-8">
      {open ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
    </button>
  }

  return <div ref={table} className="min-w-0">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3">
      <input type="search" aria-label="Find supplier or invoice number" placeholder="Find supplier or invoice no."
        value={search} onChange={event => setSearch(event.target.value)}
        className="h-9 min-w-0 grow rounded-sm border px-2.5 text-sm placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-primary sm:max-w-64" />
      <select aria-label="Due date" value={dueFilter} onChange={event => setDueFilter(event.target.value as keyof typeof dueFilters)}
        className="h-9 min-w-0 rounded-sm border bg-surface px-2 text-sm focus-visible:outline-2 focus-visible:outline-primary">
        {Object.entries(dueFilters).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <div role="group" aria-label="Filter invoices by risk" className="flex flex-wrap gap-x-3 gap-y-0">
        {(['all', 'red', 'yellow', 'green'] as const).map(level =>
          <button type="button" key={level} aria-pressed={filter === level} onClick={() => setFilter(level)}
            className="inline-flex min-h-8 cursor-pointer items-center gap-1 border-b-2 border-transparent text-sm text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary aria-pressed:border-primary aria-pressed:font-semibold aria-pressed:text-foreground">
            {level === 'all' ? 'All' : risk[level].label}
            <span className="tabular-nums">{counts[level]}</span>
          </button>)}
      </div>
    </div>
    <ul className="divide-y border-t md:hidden">{rows.map(i => {
      const open = selectedId === i.id
      return <li key={i.id} className={settled(i) ? 'bg-background text-muted-foreground' : ''}>
        <div className={`grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-2 py-2.5 ${open ? 'bg-muted' : ''}`}>
          <div className="min-w-0"><InvoiceLabel invoice={i} /></div>
          <div className="flex items-start gap-1">
            <div className="pt-1 text-right">
              <p className="text-sm font-semibold tabular-nums text-foreground">{formatAmount(i.amount, i.currency)}</p>
              {i.due_date && <p className="text-xs"><DueDate date={i.due_date} overdue={overdue(i)} /></p>}
            </div>
            {detailToggle(i)}
          </div>
          <div className="col-span-2 mt-1 text-sm [&_button]:min-h-8">{nextStep(i)}</div>
        </div>
        {open && <RiskCard invoice={i} {...controls} />}
      </li>
    })}</ul>
    <Table containerClassName="hidden md:block" className="[&_td]:px-2.5 [&_td]:py-2 [&_td]:align-middle [&_th]:h-9 [&_th]:px-2.5">
      <TableHeader className="border-y bg-background"><TableRow>
        {['Supplier / invoice', 'Amount', 'Due date', 'Next step or status'].map(label =>
          <TableHead key={label} className={label === 'Amount' ? 'text-right' : ''}>{label}</TableHead>)}
        <TableHead><span className="sr-only">Details</span></TableHead>
      </TableRow></TableHeader>
      <TableBody>{rows.map(i => <Fragment key={i.id}><TableRow onClick={() => toggleDetails(i.id)}
        data-state={selectedId === i.id ? 'selected' : undefined}
        className={`cursor-pointer ${settled(i) ? 'text-muted-foreground bg-background' : ''}`}>
        <TableCell className="w-[48%]"><InvoiceLabel invoice={i} /></TableCell>
        <TableCell className="w-[15%] whitespace-nowrap text-right font-semibold tabular-nums">{formatAmount(i.amount, i.currency)}</TableCell>
        <TableCell className="w-[15%]">{i.due_date ? <DueDate date={i.due_date} overdue={overdue(i)} /> : <span aria-label="No due date">—</span>}</TableCell>
        <TableCell>{nextStep(i)}</TableCell>
        <TableCell className="w-12">{detailToggle(i)}</TableCell>
      </TableRow>
      {selectedId === i.id && <TableRow><TableCell colSpan={5}><RiskCard invoice={i} {...controls} /></TableCell></TableRow>}
      </Fragment>)}</TableBody>
    </Table>
    {!rows.length && <div className="flex items-center gap-3 py-4 text-sm">
      <p role="status" className="text-muted-foreground">{invoices.length ? 'No invoices match your search and filters.' : 'No invoices for this payment day.'}</p>
      {!!invoices.length && <button type="button" className={actionClass} onClick={clearFilters}>Clear filters</button>}
    </div>}
  </div>
}
