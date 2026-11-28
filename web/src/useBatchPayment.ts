import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { api, USE_MOCK } from './api/client'
import { ApiError } from './api/http'
import type { PayResponse } from './api/types'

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

interface Payment {
  request_id: string
  ids: string[]
  response?: PayResponse
  // Keep completed or uncertain invoice IDs out of subsequent batches even on a stale day.
  held: string[]
  unknownIds?: string[]
}

function read(): Payment | null {
  const raw = localStorage.getItem(storageKey())
  if (!raw) return null
  const saved = JSON.parse(raw)
  if (!saved?.request_id || !Array.isArray(saved.ids) || !Array.isArray(saved.held)) {
    throw new Error('Invalid payment record')
  }
  return saved
}

function unresolved(payment: Payment | null) {
  return !!payment && (!payment.response || payment.response.status === 'submitted')
}

function received(payment: Payment, response: PayResponse): Payment {
  if (!Array.isArray(response.rejected) || !Array.isArray(response.recipients) || !Number.isFinite(response.total)) {
    throw new Error('Incomplete batch response')
  }
  const rejected = new Set(response.rejected.map(item => item.id))
  const accepted = payment.ids.filter(id => !rejected.has(id))
  if (!response.batch_id && response.status !== 'unknown' && (response.status !== 'failed' || accepted.length)) {
    throw new Error('Incomplete batch response')
  }
  const held = response.status === 'submitted' ? payment.held : [...new Set([...payment.held, ...accepted])]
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
  const posting = useRef(false)

  useEffect(() => {
    function restore() {
      try {
        setPayment(read())
        setReady(true)
        setRetry(false)
      } catch {
        setReady(false)
        toast.error('Cannot access the saved payment. Payment submission is disabled.')
      }
    }
    restore()
    function changed(event: StorageEvent) {
      if (event.key === storageKey() || event.key === null) restore()
    }
    window.addEventListener('storage', changed)
    return () => window.removeEventListener('storage', changed)
  }, [])

  function save(next: Payment) {
    localStorage.setItem(storageKey(), JSON.stringify(next))
    setPayment(next)
    setRetry(false)
    setPollError(false)
  }

  useEffect(() => {
    if (!payment || !ready || sending || !unresolved(payment)) return
    const current = payment
    const batch = current.response
    let active = true
    let timer: number
    async function poll() {
      try {
        const response = batch?.batch_id
          ? { ...batch, ...await api.batchStatus(batch.batch_id) }
          : await api.payLookup(current.request_id)
        if (!active) return
        if (!batch || response.status !== 'submitted') {
          await navigator.locks.request(storageKey(), () => {
            if (!active) return
            const latest = read()
            if (latest?.request_id !== current.request_id || !unresolved(latest)) return
            save(received(latest, response))
          })
          await refresh()
          return
        }
        setPollError(false)
      } catch (error) {
        if (!active) return
        const missing = !batch && error instanceof ApiError && error.status === 404
        setRetry(missing)
        setPollError(!missing)
      }
      if (active) timer = window.setTimeout(poll, batch ? 1000 : 3000)
    }
    timer = window.setTimeout(poll, batch ? 1000 : 3000)
    return () => { active = false; window.clearTimeout(timer) }
  }, [payment, ready, sending, refresh])

  async function submit(ids: string[], resend = false) {
    if (!ready || posting.current || !ids.length || !begin()) return
    posting.current = true
    setSending(true)
    try {
      await navigator.locks.request(storageKey(), async () => {
        const previous = read()
        if (resend) {
          if (!retry || !previous || previous.request_id !== payment?.request_id || previous.response) return
        } else if (unresolved(previous) || ids.some(id => previous?.held.includes(id))) return
        const next: Payment = resend && previous ? previous : {
          request_id: crypto.randomUUID(), ids, held: previous?.held ?? [], unknownIds: previous?.unknownIds,
        }
        save(next)
        try {
          save(received(next, await api.pay(next.ids, next.request_id)))
        } catch {
          // The durable request is recovered by lookup. Never issue another POST here.
          return
        }
        await refresh()
      })
    } catch {
      toast.error('Could not securely store or submit this payment. Check the payment status.')
    } finally {
      posting.current = false
      setSending(false)
      end()
    }
  }
  return { payment, sending, retry, pollError, submit, locked: !ready || sending || unresolved(payment) }
}
