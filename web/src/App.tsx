import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, CalendarDays, ShieldCheck } from 'lucide-react'
import { api, USE_MOCK } from '@/api/client'
import { toast } from 'sonner'
import { Toaster } from '@/components/ui/sonner'
import { ApiError } from '@/api/http'
import type { Decision } from '@/components/RiskCard'
import type { Day, Invoice } from '@/api/types'
import { InvoiceTable } from '@/components/InvoiceTable'
import { PaymentSummary } from '@/components/PaymentSummary'
import { Card } from '@/components/ui/card'

import { useBatchPayment } from './useBatchPayment'
import { BatchPayment } from './components/BatchPayment'

export default function App() {
  const [snapshot, setSnapshot] = useState<{ day: Day; loadedAt: Date }>()
  const [loadFailed, setLoadFailed] = useState(false)

  const [busy, setBusy] = useState(false)
  const mutating = useRef(false)
  const generation = useRef(0)

  function begin() {
    if (mutating.current || loadFailed) return false
    mutating.current = true
    generation.current++
    setBusy(true)
    return true
  }
  function end() {
    mutating.current = false
    setBusy(false)
  }
  const refreshDay = useCallback(async () => {
    const version = ++generation.current
    try {
      const day = await api.getDay()
      if (version === generation.current) {
        setSnapshot({ day, loadedAt: new Date() })
        setLoadFailed(false)
      }
    } catch {
      if (version === generation.current) setLoadFailed(true)
      throw new Error('Could not refresh the payment day.')
    }
  }, [])
  const batch = useBatchPayment(refreshDay, begin, end)

  async function applyDecision(invoice: Invoice, decision: Decision) {
    if (batch.locked || !begin()) return
    let applied = false
    try {
      await api[decision](invoice.id)
      applied = true
    } catch (error) {
      toast.error(error instanceof ApiError && error.status === 409 ? error.message : 'Could not confirm the outcome. Check the refreshed invoice.')
    }
    try {
      await refreshDay()
      if (applied) toast.success(decision === 'confirm' ? 'Supplier details confirmed' : 'Invoice marked as not to be paid')
    } catch {
      setLoadFailed(true)
      toast.error('Could not refresh the payment day.')
    } finally {
      end()
    }
  }

  useEffect(() => {
    let loading = false
    async function refresh() {
      if (loading || mutating.current) return
      loading = true
      try { await refreshDay() } catch { /* Offline state is set by refreshDay. */ }
      finally { loading = false }
    }
    void refresh()
    const timer = USE_MOCK ? undefined : window.setInterval(refresh, 5_000)
    return () => {
      generation.current++
      window.clearInterval(timer)
    }
  }, [refreshDay])

  const day = snapshot?.day
  return <div className="flex min-h-screen flex-col">
    <header className="border-b bg-surface">
      <div className="mx-auto flex max-w-[1512px] items-center justify-between gap-4 px-5 py-4 lg:px-9">
        <div className="flex items-center gap-3">
          <span className="rounded-lg bg-primary p-2.5 text-white"><ShieldCheck size={26} /></span>
          <div><p className="text-xl font-bold tracking-tight">Jinius Guard</p>
            <p className="text-sm text-muted-foreground">Business payment protection</p></div>
        </div>
        {USE_MOCK && <span className="rounded-md border bg-muted px-3 py-1.5 text-xs font-bold tracking-widest">DEMO DATA</span>}
      </div>
    </header>
    <main className="mx-auto w-full max-w-[1512px] flex-1 px-5 py-8 lg:px-9">
      {loadFailed && <div role="alert" className="mb-5 rounded-lg border bg-warning-background p-4 text-warning">
        {USE_MOCK ? 'Could not load demo data' : 'Server offline — data may be out of date'}
        {snapshot && <p>Last updated {snapshot.loadedAt.toLocaleString('en-GB')}</p>}
      </div>}
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-semibold tracking-tight">Payment overview</h1>
        {day && <p className="flex items-center gap-2 text-sm"><CalendarDays size={17} aria-hidden="true" />
          Payment day <time className="font-semibold" dateTime={day.pay_day}>{new Intl.DateTimeFormat('en-GB', {
            day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC',
          }).format(new Date(day.pay_day))}</time></p>}
      </div>
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(300px,22%)]">
        <div className="grid min-w-0 gap-5">
          {day ? <><PaymentSummary summary={day.summary} /><BatchPayment invoices={day.invoices} batch={batch} disabled={busy || loadFailed} />
              <InvoiceTable invoices={day.invoices} uncertainIds={batch.payment && !batch.payment.response ? batch.payment.ids : []} disabled={busy || loadFailed || batch.locked} onDecision={applyDecision} /></>
            : <Card role="status" className="p-6 shadow-none">{loadFailed ? 'Invoice data is unavailable.' : 'Loading invoices…'}</Card>}
        </div>
        <Card className="overflow-hidden shadow-none">
          <aside aria-labelledby="activity-heading">
            <h2 id="activity-heading" className="flex items-center gap-2 border-b px-5 py-4 text-lg font-semibold"><Activity size={19} />Integration activity</h2>
            <p className="px-5 py-6 text-sm text-muted-foreground">The API activity feed will appear here.</p>
          </aside>
        </Card>
      </div>
    </main>
    <Toaster />
    <footer className="border-t bg-surface px-5 py-4 text-center text-sm text-muted-foreground">Independent prototype developed for BoC Fintech Hackathon 7.0. Not an official banking application.</footer>
  </div>
}
