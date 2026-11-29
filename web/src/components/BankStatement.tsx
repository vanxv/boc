import { useEffect, useState } from 'react'
import { Landmark } from 'lucide-react'
import { api } from '@/api/client'
import { formatAmount } from '@/lib/utils'
import { Button } from './ui/button'
import { Card } from './ui/card'

function useBankData<T>(load: () => Promise<T>, version: string) {
  const [result, setResult] = useState<{ version: string; value: T | null }>()
  useEffect(() => {
    let active = true
    load().then(value => { if (active) setResult({ version, value }) },
      () => { if (active) setResult({ version, value: null }) })
    return () => { active = false }
  }, [load, version])
  return result?.version === version ? result.value : undefined
}

function AccountBalance({ version }: { version: string }) {
  const balance = useBankData(api.getBalance, version)
  if (balance === undefined) return <p role="status">Loading balance…</p>
  if (balance === null) return <p role="status">Account balance unavailable.</p>
  return <div className="mt-2"><strong>{balance.origin}</strong>
    {balance.rows.length ? <ul>{balance.rows.map((row, i) => <li key={i}>{row.type ?? 'Balance'} · {
      row.amount === null || !Number.isFinite(Number(row.amount)) ? '—' : formatAmount(Number(row.amount), row.currency)
    }</li>)}</ul> : <p>No balances available.</p>}
  </div>
}

export function BankStatement({ resetVersion, invoiceVersion }: { resetVersion: number; invoiceVersion: string }) {
  const [refresh, setRefresh] = useState(0)
  const version = resetVersion + '/' + refresh
  const statement = useBankData(api.getStatement, version)
  const report = useBankData(api.getReconciliation, version + invoiceVersion)
  const [showBalance, setShowBalance] = useState(false)
  const [expanded, setExpanded] = useState(false)
  return <Card className="space-y-3 p-5 shadow-none" aria-labelledby="statement-heading">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 id="statement-heading" className="flex items-center gap-2 text-lg font-semibold"><Landmark size={18} aria-hidden="true" />Bank account statement</h2>
      <Button variant="outline" size="sm" onClick={() => setRefresh(n => n + 1)}>Refresh bank data</Button>
    </div>
    {statement === undefined ? <p role="status">Loading the statement…</p>
      : statement === null ? <p role="status">Bank statement unavailable.</p> : <>
        <p className="rounded-md bg-muted px-3 py-2 text-sm"><strong>Bank of Cyprus sandbox — test account.</strong>{' '}
          Dates and descriptions are the bank's own test data, not this client's payments.</p>
        <p className="text-sm text-muted-foreground"><strong>{statement.origin}</strong>
          {statement.cached && ' · Cached'}{statement.fetched_at && ' · Retrieved ' + new Date(statement.fetched_at).toLocaleString('en-GB', { timeZone: 'Europe/Nicosia' }) + ' (Cyprus)'}</p>
        {statement.rows.length ? <ul className="divide-y text-sm">
          {(expanded ? statement.rows : statement.rows.slice(0, 5)).map((r, i) => <li key={i} className="flex justify-between gap-4 py-1">
            <span>{r.date ?? '—'} · {r.reference || 'No description'}</span>
            <span className="whitespace-nowrap tabular-nums">{r.direction} {r.amount === null ? '—' : formatAmount(r.amount, r.currency)}</span>
          </li>)}</ul> : <p>No transactions in the statement period.</p>}
        {statement.rows.length > 5 && <Button size="sm" variant="outline" onClick={() => setExpanded(!expanded)}>{expanded ? 'Show fewer transactions' : 'Show all ' + statement.rows.length + ' transactions'}</Button>}
      </>}
    <details className="border-t pt-2 text-sm" onToggle={event => setShowBalance(event.currentTarget.open)}>
      <summary className="cursor-pointer font-semibold">Account balance</summary>
      {showBalance && <AccountBalance version={version} />}
    </details>
    <details className="border-t pt-2 text-sm">
      <summary className="cursor-pointer font-semibold">Invoice reconciliation{report && ' · ' + report.origin}</summary>
      <p className="my-2 text-muted-foreground">Matches compare debit amounts, currencies and invoice references. Payment status comes from the payment ledger.</p>
      {report === undefined ? <p role="status">Loading reconciliation…</p> : report === null ? <p role="status">Reconciliation unavailable.</p> : <>
        <p>{report.summary.matched} matched · {report.summary.ambiguous} ambiguous · {report.summary.unmatched} unmatched · {report.unexplained_debits} unexplained debits</p>
        {report.items.length ? <ul className="mt-2 divide-y">{report.items.map(item => <li key={item.id} className="flex flex-wrap justify-between gap-x-4 py-1">
          <span>{item.invoice_no} · {item.execution_origin === 'MOCK' && 'Simulated · '}{item.payment_status}</span><span>{item.match}{item.date && ' · ' + item.date}</span>
          {item.alert && <strong className="w-full text-warning">Review paid invoice missing from the statement</strong>}
        </li>)}</ul> : <p>No invoices to reconcile.</p>}
      </>}
    </details>
  </Card>
}
