import { request, requestJson } from './http'
import { mockApi } from './mock'
import type { GuardApi } from './types'

// The real backend by default. The local mock only on an explicit VITE_USE_MOCK=true (shows "DEMO DATA").
export const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true'

const post = { method: 'POST' }
function postJson(body: object): RequestInit {
  return { ...post, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}

const serverApi: GuardApi = {
  reloadInvoices: () => requestJson('/api/day/refresh', post),
  getDay: () => requestJson('/api/day'),
  confirm: (id) => requestJson(`/api/invoices/${encodeURIComponent(id)}/confirm`, post),
  cancel: (id) => requestJson(`/api/invoices/${encodeURIComponent(id)}/cancel`, post),
  getManualDetails: (id, revision) => requestJson(`/api/invoices/${encodeURIComponent(id)}/manual-details?revision=${encodeURIComponent(revision)}`),
  recordManualPayment: (id, revision, outcome) => requestJson(`/api/invoices/${encodeURIComponent(id)}/manual-payment`, postJson({ revision, outcome })),
  async resetDemo() {
    await request('/api/demo/reset', post)
  },
  simulateApi: () => requestJson('/api/demo/simulate_api', post),
  async simulateTimeout(on) {
    await request('/api/demo/simulate_timeout', postJson({ on }))
  },
  pay: (ids, requestId, revisions) => requestJson('/api/pay', postJson({ ids, request_id: requestId, revisions })),
  payLookup: (requestId) => requestJson(`/api/pay/${encodeURIComponent(requestId)}`),
  batchStatus: (id) => requestJson(`/api/batches/${encodeURIComponent(id)}`),
  getLog: () => requestJson('/api/log'),
  getBalance: () => requestJson('/api/boc/balance'),
  getReconciliation: () => requestJson('/api/reconciliation'),
  getStatement: () => requestJson('/api/boc/statement'),
}

export const api = USE_MOCK ? mockApi : serverApi
