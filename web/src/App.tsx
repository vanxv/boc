import { useState } from 'react'
import { CalendarDays, ShieldCheck } from 'lucide-react'
import { api, USE_MOCK } from '@/api/client'
import { toast } from 'sonner'
import { Toaster } from '@/components/ui/sonner'
import { ApiError, NetworkError } from '@/api/http'
import type { Decision } from '@/components/RiskCard'
import type { Invoice } from '@/api/types'
import { ApiLog } from '@/components/ApiLog'
import { DemoMenu } from '@/components/DemoMenu'
import { InvoiceTable } from '@/components/InvoiceTable'
import { BankStatement } from '@/components/BankStatement'
import { JiniusCounter } from '@/components/JiniusCounter'
import { PaymentSummary } from '@/components/PaymentSummary'
import { EmailDemo } from '@/components/demo/EmailDemo'
import { VoPDemo } from '@/components/demo/VoPDemo'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { useDay } from '@/hooks/useDay'

import { tryPaymentMutation, useBatchPayment } from './useBatchPayment'
import { BatchPayment } from './components/BatchPayment'

export default function App() {
  const screen = new URLSearchParams(window.location.search).get('screen')
  if (screen === 'email') return <EmailDemo />
  if (screen === 'vop') return <VoPDemo />
  return <Dashboard />
}

function Dashboard() {
  const { snapshot, unauthorized, loadFailed, busy, begin, end, refreshDay } = useDay()
  const batch = useBatchPayment(refreshDay, begin, end)
  const [resetVersion, setResetVersion] = useState(0)

  async function runDemoUpdate(action: () => Promise<boolean | undefined>) {
    if (!begin()) return false
    try {
      return (await action()) ?? false
    } catch (error) {
      if (error instanceof NetworkError) await refreshDay().catch(() => {})
      throw error
    } finally {
      end()
    }
  }

  function simulateTimeout(on: boolean) {
    return runDemoUpdate(() => tryPaymentMutation(async () => {
      await api.simulateTimeout(on)
      await refreshDay()
      return true
    }))
  }

  function resetDemo() {
    return runDemoUpdate(async () => {
      if (!await batch.resetDemo()) return false
      setResetVersion(version => version + 1)
      return true
    })
  }

  async function applyDecision(invoice: Invoice, decision: Decision) {
    if (batch.locked || !begin()) return
    try {
      const attempted = await tryPaymentMutation(async () => {
        let applied = false
        try {
          await api[decision](invoice.id)
          applied = true
        } catch (error) {
          toast.error(error instanceof ApiError ? error.message : 'Could not confirm the outcome. Check the refreshed invoice.')
        }
        try {
          await refreshDay()
          if (applied) toast.success(decision === 'confirm' ? 'Supplier details confirmed' : 'Invoice marked as not to be paid')
        } catch {
          toast.error('Could not refresh the payment day.')
        }
        return true
      })
      if (!attempted) toast.error('A payment or demo update is in progress. Try again.')
    } catch {
      toast.error('Could not safely update this invoice. Try again.')
    } finally {
      end()
    }
  }

  const day = snapshot?.day
  const invoices = day?.invoices.map((invoice): Invoice => {
    if (batch.payment?.unknownIds?.includes(invoice.id)
      && (invoice.payment_status === 'unpaid' || invoice.payment_status === 'pending')) {
      return { ...invoice, payment_status: 'unknown' }
    }
    return invoice
  })
  return <div className="flex min-h-screen flex-col">
    <header className="border-b bg-surface">
      <div className="mx-auto flex max-w-[1512px] items-center justify-between gap-4 px-5 py-4 lg:px-9">
        <div className="flex items-center gap-3">
          <span className="rounded-lg bg-primary p-2.5 text-white"><ShieldCheck size={26} /></span>
          <div><p className="text-xl font-bold tracking-tight">Jinius Guard</p>
            <p className="text-sm text-muted-foreground">Business payment protection</p></div>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {USE_MOCK && <span className="rounded-md border bg-muted px-3 py-1.5 text-xs font-bold tracking-widest">DEMO DATA</span>}
          <DemoMenu liveChannel={snapshot?.day.channel_origin === 'LIVE'} beginCheck={begin} endCheck={end} demo={snapshot?.day.demo} disabled={!snapshot || loadFailed || busy} resetPending={batch.resetPending} onSimulateTimeout={simulateTimeout} onReset={resetDemo} />
        </div>
      </div>
    </header>
    <main className="mx-auto w-full max-w-[1512px] flex-1 px-5 py-6 lg:px-9">
      {loadFailed && <div role="alert" className="mb-5 rounded-lg border bg-warning-background p-4 text-warning">
        {unauthorized ? 'Access required. Open the dashboard link from the local Guard console.' : USE_MOCK ? 'Could not load demo data' : 'Server offline — data may be out of date'}
        {snapshot && <p>Last updated {snapshot.loadedAt.toLocaleString('en-GB', { timeZone: 'Europe/Nicosia' })}</p>}
      </div>}
      {batch.resetPending && !busy && <p role="alert" className="mb-5 rounded-lg border bg-warning-background p-4 text-warning">
        Demo reset is unconfirmed. Payment actions are paused until a reset succeeds.
      </p>}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-semibold tracking-tight">Payment overview</h1>
        <div className="flex items-center gap-3">
        {day && <p className="flex items-center gap-2 text-sm"><CalendarDays size={17} aria-hidden="true" />
          Payment day <time className="font-semibold" dateTime={day.pay_day}>{new Intl.DateTimeFormat('en-GB', {
            day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC',
          }).format(new Date(day.pay_day))}</time></p>}
        {day && <Button size="sm" variant="outline" disabled={busy || loadFailed || batch.locked}
          onClick={() => { if (begin()) void refreshDay(true).catch(() => toast.error('Invoice refresh failed.')).finally(end) }}>Refresh invoices</Button>}
        </div>
      </div>
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(300px,22%)]">
        <div className="grid min-w-0 gap-5">
          {day && invoices ? <><PaymentSummary summary={day.summary} /><BatchPayment channelOrigin={day.channel_origin} invoices={invoices} batch={batch} disabled={busy || loadFailed} />
              <InvoiceTable simulated={day.channel_origin === 'MOCK'} key={resetVersion} invoices={invoices} uncertainIds={batch.payment && !batch.payment.response ? batch.payment.ids : []} disabled={busy || loadFailed || batch.locked} onDecision={applyDecision} />
              <JiniusCounter source={day.jinius_origin} count={invoices.filter(i => i.channel === 'jinius').length} counter={day.jinius_counter} /><BankStatement resetVersion={resetVersion} invoiceVersion={JSON.stringify(invoices.map(i => [i.id, i.revision, i.payment_status]))} /></>
            : <Card role="status" className="p-6 shadow-none">{loadFailed ? 'Invoice data is unavailable.' : 'Loading invoices…'}</Card>}
        </div>
        <ApiLog resetVersion={resetVersion} />
      </div>
    </main>
    <Toaster />
    <footer className="border-t bg-surface px-5 py-4 text-center text-sm text-muted-foreground">Independent prototype developed for BoC Fintech Hackathon 7.0. Not an official banking application.</footer>
  </div>
}
