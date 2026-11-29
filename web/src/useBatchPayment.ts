import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { api, USE_MOCK } from './api/client'
import { ApiError } from './api/http'
import type { BatchStatus, PayResponse } from './api/types'

function storageKey() {
  if (!USE_MOCK) return 'pendingPayRequest:server'
  // Each tab has its own session-backed mock API and batch ledger.
  let session = sessionStorage.getItem('jinius-guard:mock:payment-session')
  if (!session) {
    session = crypto.randomUUID()
    sessionStorage.setItem('jinius-guard:mock:payment-session', session)
  }
  return 'pendingPayRequest:mock:' + session
}

function resetKey(paymentKey: string) {
  return paymentKey + ':reset-pending'
}

function hasPendingReset(paymentKey: string) {
  return localStorage.getItem(resetKey(paymentKey)) !== null
}

async function tryPaymentLock<T>(action: (key: string) => Promise<T | undefined>) {
  const key = storageKey()
  return await navigator.locks.request(key, { ifAvailable: true }, async lock => {
    if (lock) return action(key)
  })
}

export function tryPaymentMutation<T>(action: () => Promise<T>) {
  return tryPaymentLock(async key => {
    if (!hasPendingReset(key)) return action()
  })
}

type PaymentResult = Omit<PayResponse, 'status'> & { status: PayResponse['status'] | BatchStatus; unpaid_ids?: string[] }

interface Payment {
  request_id: string
  ids: string[]
  revisions?: Record<string, string>
  response?: PaymentResult
  // Keep completed or uncertain invoice IDs out of subsequent batches even on a stale day.
  held: string[]
  unknownIds?: string[]
}

function read(): Payment | null {
  const raw = localStorage.getItem(storageKey())
  if (!raw) return null
  const saved: Payment = JSON.parse(raw)
  if (!saved?.request_id || !Array.isArray(saved.ids) || !Array.isArray(saved.held)) {
    throw new Error('Invalid payment record')
  }
  if (saved.response?.status === 'failed' && saved.response.batch_id === null) {
    return received(saved, { ...saved.response, status: 'rejected' })
  }
  return saved
}

function unresolved(payment: Payment | null) {
  return !!payment && (!payment.response || payment.response.status === 'submitted')
}

function received(payment: Payment, response: PaymentResult): Payment {
  if (!Array.isArray(response.rejected) || !Array.isArray(response.recipients) || !Number.isFinite(response.total)) {
    throw new Error('Incomplete batch response')
  }
  const rejected = new Set(response.rejected.map(item => item.id))
  const accepted = payment.ids.filter(id => !rejected.has(id))
  if (response.status === 'rejected') {
    if (response.batch_id !== null || response.total !== 0 || response.recipients.length || accepted.length) {
      throw new Error('Inconsistent payment rejection')
    }
    return { ...payment, response }
  }
  if (!response.batch_id && response.status !== 'unknown') {
    throw new Error('Incomplete batch response')
  }
  // Jinius said "failed": no money moved, the invoices are payable again (the server is the authority).
  const held = response.status === 'submitted' || response.status === 'failed'
    ? payment.held : [...new Set([...payment.held, ...accepted.filter(id => response.status !== 'partial' || !response.unpaid_ids?.includes(id))])]
  const unknownIds = response.status === 'unknown'
    ? [...new Set([...(payment.unknownIds ?? []), ...accepted])]
    : payment.unknownIds
  return { ...payment, response, held, unknownIds }
}

export function useBatchPayment(refresh: () => Promise<void>, begin: () => boolean, end: () => void) {
  const [payment, setPayment] = useState<Payment | null>(null)
  const [ready, setReady] = useState(false)
  const [sending, setSending] = useState(false)
  const [retry, setRetry] = useState(false)
  const [pollError, setPollError] = useState(false)
  const [resetPending, setResetPending] = useState(false)
  const posting = useRef(false)

  useEffect(() => {
    let key: string | undefined
    function restore() {
      try {
        key = storageKey()
        setResetPending(hasPendingReset(key))
        setPayment(read())
        setReady(true)
        setRetry(false)
        setPollError(false)
      } catch {
        setReady(false)
        toast.error('Cannot access the saved payment. Payment submission is disabled.')
      }
    }
    restore()
    function changed(event: StorageEvent) {
      if (event.key === null || (key && (event.key === key || event.key === resetKey(key)))) restore()
    }
    window.addEventListener('storage', changed)
    return () => window.removeEventListener('storage', changed)
  }, [])

  // The server ledger was reset behind this browser's back (demo.sh restart, reset from another tab):
  // it no longer knows the saved batch, so the saved payment and its held invoices are stale.
  // A batch the server still knows (paid, unknown after a timeout) is kept.
  const savedBatch = payment?.response?.batch_id
  useEffect(() => {
    if (USE_MOCK || !ready || !savedBatch) return
    let active = true
    api.batchStatus(savedBatch).catch(error => {
      if (!active || !(error instanceof ApiError) || error.status !== 404) return
      const key = storageKey()
      if (read()?.response?.batch_id !== savedBatch) return
      localStorage.removeItem(key)
      setPayment(null)
      void refresh().catch(() => {})
    })
    return () => { active = false }
  }, [ready, savedBatch, refresh])

  function save(next: Payment) {
    localStorage.setItem(storageKey(), JSON.stringify(next))
    setPayment(next)
    setRetry(false)
    setPollError(false)
  }

  useEffect(() => {
    if (!payment || !ready || sending || resetPending || !unresolved(payment)) return
    const key = storageKey()
    const current = payment
    const batch = current.response
    let active = true
    let timer: number
    async function poll() {
      try {
        if (hasPendingReset(key)) return
        const response = batch?.batch_id
          ? { ...batch, ...await api.batchStatus(batch.batch_id) }
          : await api.payLookup(current.request_id)
        if (!active || hasPendingReset(key)) return
        if (batch && response.status === 'submitted' && response.jinius_status !== batch.jinius_status) {
          // Still in progress, but Jinius moved to another stage (Processing -> PendingApproval): show it.
          // Saving re-renders and restarts this poll, so stop here.
          await navigator.locks.request(key, () => {
            const latest = read()
            if (active && !hasPendingReset(key) && latest?.request_id === current.request_id && unresolved(latest)) {
              save(received(latest, response))
            }
          })
          return
        }
        if (!batch || response.status !== 'submitted') {
          const updated = await navigator.locks.request(key, () => {
            if (!active || hasPendingReset(key)) return false
            const latest = read()
            if (latest?.request_id !== current.request_id || !unresolved(latest)) return false
            save(received(latest, response))
            return true
          })
          if (updated && !hasPendingReset(key)) await refresh()
          return
        }
        setPollError(false)
      } catch (error) {
        if (!active || hasPendingReset(key)) return
        const missing = !batch && error instanceof ApiError && error.status === 404
        setRetry(missing)
        setPollError(!missing)
      }
      if (active) timer = window.setTimeout(poll, batch ? 1000 : 3000)
    }
    timer = window.setTimeout(poll, batch ? 1000 : 3000)
    return () => { active = false; window.clearTimeout(timer) }
  }, [payment, ready, sending, resetPending, refresh])

  function resetDemo() {
    return tryPaymentLock(async key => {
      const pending = hasPendingReset(key)
      // A lost response can leave the server ledger reset and the original payment still uncertain.
      localStorage.setItem(resetKey(key), 'true')
      setResetPending(true)
      setRetry(false)
      try {
        await api.resetDemo()
      } catch (error) {
        if (!pending && error instanceof ApiError && (error.status === 403 || error.status === 404)) {
          localStorage.removeItem(resetKey(key))
          setResetPending(false)
        }
        throw error
      }
      localStorage.removeItem(key)
      localStorage.removeItem(resetKey(key))
      setPayment(null)
      setPollError(false)
      setResetPending(false)
      await refresh().catch(() => {})
      return true
    })
  }

  async function submit(ids: string[], resend = false, revisions?: Record<string, string>) {
    if (!ready || posting.current || !ids.length || !begin()) return
    posting.current = true
    setSending(true)
    try {
      const attempted = await tryPaymentMutation(async () => {
        const previous = read()
        if (resend) {
          if (!retry || !previous || previous.request_id !== payment?.request_id || previous.response) return false
        } else if (unresolved(previous) || ids.some(id => previous?.held.includes(id))) return false
        const next: Payment = resend && previous ? previous : {
          request_id: crypto.randomUUID(), ids, revisions, held: previous?.held ?? [], unknownIds: previous?.unknownIds,
        }
        save(next)
        try {
          save(received(next, await api.pay(next.ids, next.request_id, next.revisions)))
        } catch {
          // The durable request is recovered by lookup. Never issue another POST here.
          return true
        }
        await refresh()
        return true
      })
      if (attempted === undefined) toast.error('A payment or demo update is in progress. Try again.')
    } catch {
      toast.error('Could not securely store or submit this payment. Check the payment status.')
    } finally {
      posting.current = false
      setSending(false)
      end()
    }
  }
  return {
    payment, sending, retry: retry && !resetPending, pollError, submit, resetDemo, resetPending,
    locked: !ready || sending || resetPending || unresolved(payment),
  }
}
