import { useEffect, useRef, useState } from 'react'
import { api } from '@/api/client'
import type { Reconciliation } from '@/api/types'
import { formatAmount } from '@/lib/utils'
import { Button } from './ui/button'

export function useBankData<T>(load: () => Promise<T>, version: string | undefined, refresh?: string) {
  const [result, setResult] = useState<{ version: string; value: T | null }>()
  useEffect(() => {
    if (version === undefined) return
    let active = true
    load().then(value => { if (active) setResult({ version, value }) },
      () => {
        if (active) setResult(previous => previous?.version === version ? previous : { version, value: null })
      })
    return () => { active = false }
  }, [load, version, refresh])
  return result && result.version === version ? result.value : undefined
}

function AccountBalance({ version }: { version: string }) {
  const balance = useBankData(api.getBalance, version)
  if (balance === undefined) return <p role="status">Loading balance…</p>
  if (balance === null) return <p role="status">Account balance unavailable.</p>
  return <div className="text-sm"><p className="text-muted-foreground">{balance.origin}</p>
    {balance.rows.length ? <ul>{balance.rows.map((row, i) => <li key={i}>{row.type ?? 'Balance'} · {
      row.amount === null || !Number.isFinite(Number(row.amount)) ? '—' : formatAmount(Number(row.amount), row.currency)
    }</li>)}</ul> : <p>No balances available.</p>}
  </div>
}

export function BankStatement({ version, report, onRefresh }: {
  version: string; report: Reconciliation | null | undefined; onRefresh: () => void
}) {
  const panel = useRef<HTMLElement>(null)
  const [open, setOpen] = useState(false)
  const statement = useBankData(api.getStatement, open ? version : undefined)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    const element = panel.current
    if (!element) return
    const updateOpen = () => setOpen(element.matches(':popover-open'))
    element.addEventListener('toggle', updateOpen)
    return () => element.removeEventListener('toggle', updateOpen)
  }, [])

  return <section ref={panel} id="bank-account" aria-label="Bank account details" {...{ popover: 'auto' }}
    className="space-y-3 rounded-md border bg-popover p-4 text-popover-foreground shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground"><strong className="text-foreground">Bank of Cyprus sandbox.</strong> Transactions come from the bank’s test data.</p>
        <Button variant="outline" size="sm" onClick={onRefresh}>Refresh bank data</Button>
      </div>
      <section aria-labelledby="balance-heading" className="space-y-1">
        <h2 id="balance-heading" className="text-sm font-semibold">Account balance</h2>
        {open && <AccountBalance version={version} />}
      </section>
      <section aria-labelledby="statement-heading" className="space-y-1 border-t pt-2 text-sm">
        <h2 id="statement-heading" className="font-semibold">Bank statement</h2>
        {statement === undefined ? <p role="status">Loading the statement…</p>
          : statement === null ? <p role="status">Bank statement unavailable.</p> : <>
            <p className="text-muted-foreground"><strong>{statement.origin}</strong>
              {statement.cached && ' · Cached'}{statement.fetched_at && ' · Retrieved ' + new Date(statement.fetched_at).toLocaleString('en-GB', { timeZone: 'Europe/Nicosia' }) + ' (Cyprus)'}</p>
            {statement.rows.length ? <ul className="divide-y">
              {(expanded ? statement.rows : statement.rows.slice(0, 5)).map((r, i) => <li key={i} className="flex justify-between gap-4 py-1">
                <span className="min-w-0 wrap-anywhere">{r.date ?? '—'} · {r.reference || 'No description'}</span>
                <span className="whitespace-nowrap tabular-nums">{r.direction} {r.amount === null ? '—' : formatAmount(r.amount, r.currency)}</span>
              </li>)}</ul> : <p>No transactions in the statement period.</p>}
            {statement.rows.length > 5 && <Button size="sm" variant="outline" onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer transactions' : 'Show all ' + statement.rows.length + ' transactions'}</Button>}
          </>}
      </section>
      <details className="border-t pt-2 text-sm">
        <summary className="cursor-pointer font-semibold">Invoice reconciliation{report && ' · ' + report.origin}</summary>
        <p className="my-2 text-muted-foreground">Matches compare debit amounts, currencies and invoice references. Payment status comes from the payment ledger.</p>
        {report === undefined ? <p role="status">Loading reconciliation…</p> : report === null ? <p role="status">Reconciliation unavailable.</p> : <>
          <p>{report.summary.matched} matched · {report.summary.ambiguous} ambiguous · {report.summary.unmatched} unmatched · {report.unexplained_debits} unexplained debits</p>
          {report.items.length ? <ul className="mt-2 divide-y">{report.items.map(item => <li key={item.id} className="flex flex-wrap justify-between gap-x-4 py-1">
            <span>{item.invoice_no} · {item.execution_origin === 'MOCK' && 'Simulated · '}{item.payment_status === 'reported' ? 'Marked paid by owner' : item.payment_status}</span><span>{item.match}{item.date && ' · ' + item.date}</span>
            {item.alert && <strong className="w-full text-warning">Review paid invoice missing from the statement</strong>}
          </li>)}</ul> : <p>No invoices to reconcile.</p>}
        </>}
      </details>
  </section>
}
