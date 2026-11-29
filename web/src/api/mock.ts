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
  simulateTimeout?: boolean
}

type LegacyMockSession = Omit<MockSession, 'requests'> & {
  requests: [string, PayResponse | (Omit<PayResponse, 'status'> & { status: 'failed' })][]
}

// Prepared decisions for the review cases in the demo fixture.
const confirmedResults: Record<string, Pick<Invoice, 'risk_level' | 'score' | 'line'> | undefined> = {
  'PDF-3': { risk_level: 'green', score: 0, line: 'Supplier confirmed the new bank details by phone.' },
  'PDF-5': { risk_level: 'green', score: 0, line: 'Supplier confirmed the details by phone. No prior payments to this supplier.' },
}

const sessionKey = 'jinius-guard:mock:v1'
let session: Promise<MockSession> | undefined

async function freshSession(): Promise<MockSession> {
  return { day: await requestJson<Day>('/mock/day.json'), requests: [], batches: [] }
}

async function loadSession(): Promise<MockSession> {
  const saved = sessionStorage.getItem(sessionKey)
  if (!saved) return freshSession()
  const previous: LegacyMockSession = JSON.parse(saved)
  const state: MockSession = {
    ...previous,
    requests: previous.requests.map(([id, response]) => [
      id, response.status === 'failed' ? { ...response, status: 'rejected' } : response,
    ]),
  }
  for (const invoice of state.day.invoices) {
    // Upgrade confirmations saved by the original scaffold within this tab.
    if (invoice.risk_level === 'green' && invoice.line === 'Supplier details confirmed by phone') {
      const result = confirmedResults[invoice.id]
      if (result) Object.assign(invoice, result)
    }
  }
  return state
}

function getSession() {
  session ??= loadSession().catch((error: unknown) => {
    session = undefined
    throw error
  })
  return session
}

function timeoutSimulationEnabled(state: MockSession) {
  return state.simulateTimeout ?? (new URLSearchParams(location.search).get('simulate') === 'unknown')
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
  if (invoice.payment_status !== 'unpaid') return `payment_status_${invoice.payment_status}`
  if (invoice.risk_level !== 'green') return `risk_${invoice.risk_level}`
  if (invoice.channel === 'email_pdf') return 'channel_email_pdf_pay_in_1bank'
}

export const mockApi: GuardApi = {
  reloadInvoices: () => mockApi.getDay(),
  async getDay() {
    const state = await getSession()
    settleBatches(state)
    state.day.summary.stopped_amount = state.day.invoices
      .filter(i => i.payment_status === 'cancelled')
      .reduce((sum, i) => Math.round((sum + i.amount) * 100) / 100, 0)
    state.day.jinius_origin = 'MOCK'
    state.day.channel_origin = 'MOCK'
    state.day.demo = { enabled: true, simulate_timeout: timeoutSimulationEnabled(state) }
    return structuredClone(state.day)
  },

  async confirm(id) {
    const state = await getSession()
    const invoice = findInvoice(state, id)
    if (invoice.risk_level !== 'yellow' || invoice.payment_status !== 'unpaid') {
      throw new ApiError(409, 'Only unpaid yellow invoices can be confirmed')
    }
    const result = confirmedResults[id]
    if (!result) throw new ApiError(409, 'No confirmed demo result for this invoice')
    Object.assign(invoice, result)
    invoice.action = invoice.anomalies.length
      ? 'Review the remaining file findings before payment.'
      : invoice.channel === 'jinius' ? 'Ready to pay' : 'Pay in 1bank'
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

  async getManualDetails() {
    throw new ApiError(409, 'Verified details are unavailable in the browser demo.')
  },

  async recordManualPayment(id, revision, outcome) {
    const state = await getSession()
    const invoice = findInvoice(state, id)
    if ((invoice.revision ?? '') !== revision) throw new ApiError(409, 'Invoice details changed. Refresh invoices.')
    if (invoice.channel !== 'email_pdf' || !(invoice.amount > 0) ||
        (invoice.payment_status !== outcome && invoice.payment_status !== 'unknown' &&
          (invoice.risk_level !== 'green' || invoice.payment_status !== 'unpaid'))) {
      throw new ApiError(409, 'This invoice is unavailable for manual payment recording.')
    }
    invoice.payment_status = outcome
    save(state)
    return structuredClone(invoice)
  },

  async resetDemo() {
    const state = await freshSession()
    save(state)
    session = Promise.resolve(state)
  },

  async simulateApi() {
    throw new ApiError(503, 'API self-check requires the local Herkos server.')
  },

  async simulateTimeout(on) {
    const state = await getSession()
    state.simulateTimeout = on
    save(state)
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
    const simulateUnknown = timeoutSimulationEnabled(state)
    const status = simulateUnknown ? 'unknown' : 'submitted'
    const recipients = new Map<string, number>()
    let total = 0
    for (const { supplier, amount } of accepted) {
      const cents = Math.round(amount * 100)
      total += cents
      recipients.set(supplier, (recipients.get(supplier) ?? 0) + cents)
    }
    const response: PayResponse = {
      batch_id: batchId,
      status: batchId ? status : 'rejected',
      channel_origin: 'MOCK',
      total: total / 100,
      recipients: [...recipients].map(([supplier, cents]) => ({ supplier, amount: cents / 100 })),
      rejected,
    }
    if (batchId) {
      state.batches.push([batchId, {
        ids: accepted.map(({ id }) => id),
        settlesAt: Date.now() + 2_000,
        outcome: simulateUnknown ? 'unknown' : 'executed',
        status,
      }])
      for (const invoice of accepted) invoice.payment_status = simulateUnknown ? 'unknown' : 'pending'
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
  getBalance: async () => ({ origin: 'FIXTURE', rows: [] }),
  async getReconciliation() {
    const { invoices } = await mockApi.getDay()
    const items = invoices.filter(i => i.payment_status !== 'cancelled').map(i => ({
      id: i.id, invoice_no: i.invoice_no, payment_status: i.payment_status,
      match: 'unmatched' as const, date: null, alert: i.payment_status === 'paid',
    }))
    return { origin: 'FIXTURE', items, unexplained_debits: 0, summary: { matched: 0, ambiguous: 0, unmatched: items.length } }
  },
  getStatement: async () => ({ origin: 'FIXTURE', used_in_decision: false, fetched_at: null, cached: false, rows: [] }),
}
