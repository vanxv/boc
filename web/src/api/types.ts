export type Channel = 'jinius' | 'email_pdf'
export type Origin = 'LIVE' | 'REPLAY' | 'MOCK' | 'FIXTURE'
export type RiskLevel = 'green' | 'yellow' | 'red'
export type PaymentStatus = 'unpaid' | 'pending' | 'paid' | 'unknown' | 'cancelled'
export type BatchStatus = 'submitted' | 'executed' | 'failed' | 'unknown'
export type PayResponseStatus = 'submitted' | 'unknown' | 'rejected'

export interface CreditNote {
  no: string
  amount: number
}

export interface Invoice {
  id: string
  supplier: string
  invoice_no: string
  /** What Guard pays: invoice total less approved credit notes and earlier payments. */
  amount: number
  invoice_total: number
  credit_notes: CreditNote[]
  channel: Channel
  origin: Origin
  iban_masked: string
  risk_level: RiskLevel
  payment_status: PaymentStatus
  score: number
  line: string
  action: string
  anomalies: { code: string; text: string; detail?: string }[]
  uses_mock: boolean
}

export interface Day {
  pay_day: string
  summary: { green: number; yellow: number; red: number; checks: number; stopped_amount: number }
  jinius_counter: { outside: number; total: number }
  invoices: Invoice[]
}

export interface PayResponse {
  batch_id: string | null
  status: PayResponseStatus
  total: number
  recipients: { supplier: string; amount: number }[]
  rejected: { id: string; reason: string }[]
  channel_origin?: Origin
}

export interface LogEntry {
  ts: string
  service: 'Jinius' | 'BoC'
  method: string
  path: string
  status: number
  ms: number
  origin: Origin
}

export interface GuardApi {
  getDay(): Promise<Day>
  confirm(id: string): Promise<Invoice>
  cancel(id: string): Promise<Invoice>
  resetDemo(): Promise<void>
  simulateTimeout(on: boolean): Promise<void>
  pay(ids: string[], requestId: string): Promise<PayResponse>
  payLookup(requestId: string): Promise<PayResponse>
  batchStatus(id: string): Promise<{ status: BatchStatus }>
  getLog(): Promise<LogEntry[]>
}
