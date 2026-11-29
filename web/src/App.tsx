import { useState } from 'react'
import { Landmark, ShieldCheck } from 'lucide-react'
import { api, USE_MOCK } from '@/api/client'
import { toast } from 'sonner'
import { Toaster } from '@/components/ui/sonner'
import { ApiError, NetworkError } from '@/api/http'
import type { Decision } from '@/components/RiskCard'
import type { Invoice, ManualOutcome } from '@/api/types'
import { DemoMenu } from '@/components/DemoMenu'
import { InvoiceTable } from '@/components/InvoiceTable'
import { BankStatement, useBankData } from '@/components/BankStatement'
import type { BankMatch } from '@/components/ManualPayments'
import { JiniusCounter } from '@/components/JiniusCounter'
import { EmailDemo } from '@/components/demo/EmailDemo'
import { VoPDemo } from '@/components/demo/VoPDemo'
import { Button } from '@/components/ui/button'
import { dueDateFormat } from '@/lib/dueDates'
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
  const [bankRefresh, setBankRefresh] = useState(0)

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

  async function updateInvoice(action: () => Promise<Invoice>, success: string) {
    if (!begin()) return
    try {
      const attempted = await tryPaymentMutation(async () => {
        let applied = false
        try {
          await action()
          applied = true
        } catch (error) {
          toast.error(error instanceof ApiError ? error.message : 'Could not confirm the outcome. Check the refreshed invoice.')
        }
        try {
          await refreshDay()
          if (applied) toast.success(success)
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

  async function applyDecision(invoice: Invoice, decision: Decision) {
    if (batch.locked) return
    await updateInvoice(() => api[decision](invoice.id),
      decision === 'confirm' ? 'Supplier details confirmed' : 'Invoice marked as not to be paid')
  }

  async function recordManualPayment(invoice: Invoice, outcome: ManualOutcome) {
    await updateInvoice(() => api.recordManualPayment(invoice.id, invoice.revision ?? '', outcome),
      outcome === 'reported' ? 'Marked paid by owner' : 'Outcome recorded as unknown')
  }

  const day = snapshot?.day
  const invoices = day?.invoices.map((invoice): Invoice => {
    if (batch.payment?.unknownIds?.includes(invoice.id)
      && (invoice.payment_status === 'unpaid' || invoice.payment_status === 'pending')) {
      return { ...invoice, payment_status: 'unknown' }
    }
    return invoice
  })
  const bankVersion = resetVersion + '/' + bankRefresh
  const invoiceVersion = day ? JSON.stringify([resetVersion, day.invoices.map(i => [i.id, i.revision])]) : undefined
  const reportRefresh = JSON.stringify([bankRefresh, day?.invoices.map(i => i.payment_status)])
  const report = useBankData(api.getReconciliation, invoiceVersion, reportRefresh)
  const matches = new Map<string, BankMatch>()
  for (const item of report?.items ?? []) {
    if (item.match !== 'unmatched' && report) matches.set(item.id, { origin: report.origin, match: item.match })
  }
  return <div className="flex min-h-screen flex-col">
    <header className="border-b bg-surface">
      <div className="flex w-full flex-wrap items-center justify-between gap-x-2 gap-y-1 px-[clamp(1rem,2vw,2.5rem)] py-2">
        <div className="flex items-center gap-2">
          <ShieldCheck size={21} className="text-primary" aria-hidden="true" />
          <p className="text-lg font-semibold">Herkos</p>
          {USE_MOCK && <span className="ml-1 text-xs text-muted-foreground max-[379px]:sr-only">Demo data</span>}
        </div>
        <div className="ml-auto flex flex-wrap items-center justify-end gap-1 sm:gap-2">
          {day && <Button type="button" size="sm" variant="ghost" aria-controls="bank-account"
            {...{ popovertarget: 'bank-account' }} className="px-2 sm:px-3">
            <Landmark aria-hidden="true" className="hidden sm:block" />Bank account
          </Button>}
          <DemoMenu liveChannel={day?.channel_origin === 'LIVE'} beginCheck={begin} endCheck={end} demo={day?.demo} disabled={!snapshot || loadFailed || busy} resetPending={batch.resetPending} resetVersion={resetVersion} onSimulateTimeout={simulateTimeout} onReset={resetDemo} />
        </div>
      </div>
      {day && <BankStatement version={bankVersion} report={report} onRefresh={() => setBankRefresh(n => n + 1)} />}
    </header>
    <main className="w-full flex-1 bg-surface px-[clamp(1rem,2vw,2.5rem)] py-4">
      {loadFailed && <div role="alert" className="mb-5 rounded-lg border bg-warning-background p-4 text-warning">
        {unauthorized ? 'Access required. Open the dashboard link from the local Herkos console.' : USE_MOCK ? 'Could not load demo data' : 'Server offline — data may be out of date'}
        {snapshot && <p>Last updated {snapshot.loadedAt.toLocaleString('en-GB', { timeZone: 'Europe/Nicosia' })}</p>}
      </div>}
      {batch.resetPending && !busy && <p role="alert" className="mb-5 rounded-lg border bg-warning-background p-4 text-warning">
        Demo reset is unconfirmed. Payment actions are paused until a reset succeeds.
      </p>}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 pb-3">
        <h1 className="text-2xl font-semibold tracking-tight">Supplier invoices</h1>
        {day && <div className="flex flex-wrap items-center gap-3">
          <p className="text-sm text-muted-foreground">Payment day <time className="ml-1 font-medium text-foreground" dateTime={day.pay_day}>{dueDateFormat.format(new Date(day.pay_day))}</time></p>
          <Button size="sm" variant="outline" aria-label="Refresh invoices" disabled={busy || loadFailed || batch.locked}
            onClick={() => { if (begin()) void refreshDay(true).catch(() => toast.error('Invoice refresh failed.')).finally(end) }}>Refresh</Button>
        </div>}
      </div>
      <div className="grid min-w-0 gap-5">
        {day && invoices ? <>
          <div className="min-w-0 border-y">
            <BatchPayment channelOrigin={day.channel_origin} invoices={invoices} matches={matches} batch={batch} disabled={busy || loadFailed} onRecord={recordManualPayment} />
            <InvoiceTable simulated={day.channel_origin === 'MOCK'} key={resetVersion} invoices={invoices} matches={matches} uncertainIds={batch.payment && !batch.payment.response ? batch.payment.ids : []} disabled={busy || loadFailed || batch.locked} onDecision={applyDecision} />
          </div>
          <JiniusCounter source={day.jinius_origin} count={invoices.filter(i => i.channel === 'jinius').length} counter={day.jinius_counter} />
        </> : <p role="status" className="border-t py-4">{loadFailed ? 'Invoice data is unavailable.' : 'Loading invoices…'}</p>}
      </div>
    </main>
    <Toaster />
    <footer className="border-t bg-surface px-5 py-4 text-center text-sm text-muted-foreground">Independent prototype developed for BoC Fintech Hackathon 7.0. Not an official banking application.</footer>
  </div>
}
