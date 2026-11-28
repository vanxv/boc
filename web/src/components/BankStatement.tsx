import { useEffect, useState } from 'react'
import { Landmark } from 'lucide-react'
import { api } from '@/api/client'
import type { BankStatement as Statement } from '@/api/types'
import { eur } from './PaymentDialog'
import { Card } from './ui/card'

const originLabel = { LIVE: 'Live from Bank of Cyprus', REPLAY: 'Recorded Bank of Cyprus response', FIXTURE: 'Synthetic statement' }
const ROWS = 5

// The server caches the statement for 10 minutes (PSD2 allows ~4 reads a day without the user),
// so loading it on every visit costs no extra bank calls.
export function BankStatement({ resetVersion }: { resetVersion: number }) {
  const [statement, setStatement] = useState<Statement | null>()
  useEffect(() => {
    let active = true
    api.getStatement().then(s => { if (active) setStatement(s) }, () => { if (active) setStatement(null) })
    return () => { active = false }
  }, [resetVersion])

  const fetched = statement?.fetched_at ? new Date(statement.fetched_at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Nicosia' }) : null
  return <Card className="space-y-2 p-5 shadow-none" aria-labelledby="statement-heading">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="statement-heading" className="flex items-center gap-2 text-lg font-semibold"><Landmark size={18} aria-hidden="true" />Bank account statement</h2>
      {statement && <p className="text-sm text-muted-foreground">
        <span className="font-semibold text-foreground">{statement.origin}</span> · {originLabel[statement.origin]}{fetched && ` · updated ${fetched}`}
      </p>}
    </div>
    {statement === undefined && <p role="status" className="text-sm text-muted-foreground">Loading the statement…</p>}
    {statement === null && <p role="status" className="text-sm text-muted-foreground">The bank statement is unavailable right now.</p>}
    {statement && (statement.rows.length
      ? <ul className="max-w-xl divide-y text-sm">{statement.rows.slice(0, ROWS).map((r, i) => <li key={i} className="flex justify-between gap-4 py-1">
          <span className="truncate">{r.date ?? '—'} · {r.reference || 'No description'}</span>
          <span className="tabular-nums">{r.amount === null ? '—' : `${r.direction?.toUpperCase().startsWith('D') ? '−' : ''}${eur.format(r.amount)}`}</span>
        </li>)}</ul>
      : <p className="text-sm">No transactions in the last 90 days.</p>)}
    <p className="text-sm text-muted-foreground">For reconciliation only: the statement has no payee IBANs, so checks never use it.</p>
  </Card>
}
