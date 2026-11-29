export type Channel = 'jinius' | 'email_pdf'
export type Origin = 'LIVE' | 'REPLAY' | 'MOCK' | 'FIXTURE'
export type RiskLevel = 'green' | 'yellow' | 'red'
export type PaymentStatus = 'unpaid' | 'pending' | 'paid' | 'unknown' | 'cancelled'
export type BatchStatus = 'submitted' | 'executed' | 'partial' | 'failed' | 'unknown'
// Jinius Remittance stage of a batch (Jinius API Technical Guide): file status, then payment status
export type JiniusStatus = 'Processing' | 'ValidationSuccessful' | 'Submitted' | 'ValidationFailed' | 'Failed'
  | 'PendingApproval' | 'Paid' | 'RejectedByUser' | 'DocumentValidationFailed' | 'Expired'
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
  iban_source?: 'invoice' | 'supplier_record' | null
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
  jinius_status?: JiniusStatus | null
  jinius_errors?: string[]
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

export interface BankStatement {
  origin: 'LIVE' | 'REPLAY' | 'FIXTURE'
  used_in_decision: false
  fetched_at: string | null
  cached: boolean
  rows: { date: string | null; amount: number | null; currency: string | null; reference: string; direction: string | null; source: string }[]
}

export interface GuardApi {
  getDay(): Promise<Day>
  confirm(id: string): Promise<Invoice>
  cancel(id: string): Promise<Invoice>
  resetDemo(): Promise<void>
  simulateTimeout(on: boolean): Promise<void>
  pay(ids: string[], requestId: string): Promise<PayResponse>
  payLookup(requestId: string): Promise<PayResponse>
  batchStatus(id: string): Promise<{ status: BatchStatus; jinius_status?: JiniusStatus | null; jinius_errors?: string[] }>
  getLog(): Promise<LogEntry[]>
  getStatement(): Promise<BankStatement>
}
