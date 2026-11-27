import { ApiError, requestJson } from './http'
import type { BatchStatus, Day, GuardApi, Invoice, PayResponse } from './types'

interface Batch {
  ids: string[]
  settlesAt: number
  outcome: 'executed' | 'unknown'
  status: BatchStatus
}

interface MockSession {
  day: Day
  requests: [string, PayResponse][]
  batches: [string, Batch][]
}

const sessionKey = 'jinius-guard:mock:v1'
let session: Promise<MockSession> | undefined

async function freshSession(): Promise<MockSession> {
  return { day: await requestJson<Day>('/mock/day.json'), requests: [], batches: [] }
}

async function loadSession(): Promise<MockSession> {
  const saved = sessionStorage.getItem(sessionKey)
  return saved ? JSON.parse(saved) as MockSession : freshSession()
}

function getSession() {
  session ??= loadSession().catch((error: unknown) => {
    session = undefined
    throw error
  })
  return session
}

function save(state: MockSession) {
  sessionStorage.setItem(sessionKey, JSON.stringify(state))
}

function settleBatches(state: MockSession) {
  const now = Date.now()
  let changed = false
  for (const [, batch] of state.batches) {
    if (batch.status !== 'submitted' || batch.settlesAt > now) continue
    batch.status = batch.outcome
    const ids = new Set(batch.ids)
    for (const invoice of state.day.invoices) {
      if (ids.has(invoice.id)) {
        invoice.payment_status = batch.outcome === 'executed' ? 'paid' : 'unknown'
      }
    }
    changed = true
  }
  if (changed) save(state)
}

function findInvoice(state: MockSession, id: string) {
  const invoice = state.day.invoices.find((item) => item.id === id)
  if (!invoice) throw new ApiError(404, 'Invoice not found')
  return invoice
}

function rejectionReason(invoice: Invoice | undefined) {
  if (!invoice) return 'unknown_invoice'
  if (invoice.channel === 'email_pdf') return 'channel_email_pdf_pay_in_1bank'
  if (invoice.payment_status !== 'unpaid') return `payment_status_${invoice.payment_status}`
  if (invoice.risk_level !== 'green') return `risk_${invoice.risk_level}`
}

export const mockApi: GuardApi = {
  async getDay() {
    const state = await getSession()
    settleBatches(state)
    return structuredClone(state.day)
  },

  async confirm(id) {
    const state = await getSession()
    const invoice = findInvoice(state, id)
    if (invoice.risk_level !== 'yellow' || invoice.payment_status !== 'unpaid') {
      throw new ApiError(409, 'Only unpaid yellow invoices can be confirmed')
    }
    invoice.risk_level = 'green'
    invoice.line = 'Supplier details confirmed by phone'
    invoice.action = invoice.channel === 'jinius' ? 'Ready to pay' : 'Pay in 1bank'
    state.day.summary.yellow -= 1
    state.day.summary.green += 1
    save(state)
    return structuredClone(invoice)
  },

  async cancel(id) {
    const state = await getSession()
    const invoice = findInvoice(state, id)
    if (invoice.risk_level === 'green' || invoice.payment_status !== 'unpaid') {
      throw new ApiError(409, 'Only unpaid red or yellow invoices can be cancelled')
    }
    invoice.payment_status = 'cancelled'
    save(state)
    return structuredClone(invoice)
  },

  async resetDemo() {
    const state = await freshSession()
    save(state)
    session = Promise.resolve(state)
  },

  async pay(ids, requestId) {
    const state = await getSession()
    const previous = state.requests.find(([id]) => id === requestId)?.[1]
    if (previous) return structuredClone(previous)

    settleBatches(state)
    const invoicesById = new Map(state.day.invoices.map((invoice) => [invoice.id, invoice]))
    const accepted: Invoice[] = []
    const rejected: PayResponse['rejected'] = []
    for (const id of new Set(ids)) {
      const invoice = invoicesById.get(id)
      const reason = rejectionReason(invoice)
      if (reason) rejected.push({ id, reason })
      else if (invoice) accepted.push(invoice)
    }

    const batchId = accepted.length ? crypto.randomUUID() : null
    const response: PayResponse = {
      batch_id: batchId,
      status: batchId ? 'submitted' : 'failed',
      total: accepted.reduce((cents, { amount }) => cents + Math.round(amount * 100), 0) / 100,
      recipients: accepted.map(({ supplier, amount }) => ({ supplier, amount })),
      rejected,
    }
    if (batchId) {
      response.channel_origin = 'MOCK'
      const simulateUnknown = new URLSearchParams(location.search).get('simulate') === 'unknown'
      state.batches.push([batchId, {
        ids: accepted.map(({ id }) => id),
        settlesAt: Date.now() + 2_000,
        outcome: simulateUnknown ? 'unknown' : 'executed',
        status: 'submitted',
      }])
      for (const invoice of accepted) invoice.payment_status = 'pending'
    }
    state.requests.push([requestId, response])
    save(state)
    return structuredClone(response)
  },

  async payLookup(requestId) {
    const state = await getSession()
    const response = state.requests.find(([id]) => id === requestId)?.[1]
    if (!response) throw new ApiError(404, 'Payment request not found')
    return structuredClone(response)
  },

  async batchStatus(id) {
    const state = await getSession()
    const batch = state.batches.find(([batchId]) => batchId === id)?.[1]
    if (!batch) throw new ApiError(404, 'Payment batch not found')
    settleBatches(state)
    return { status: batch.status }
  },

  getLog: () => requestJson('/mock/log.json'),
}
