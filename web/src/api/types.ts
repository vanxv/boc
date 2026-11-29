export type Channel = 'jinius' | 'email_pdf'
export type Origin = 'LIVE' | 'REPLAY' | 'MOCK' | 'FIXTURE'
export type RiskLevel = 'green' | 'yellow' | 'red'
export type PaymentStatus = 'unpaid' | 'pending' | 'paid' | 'unknown' | 'cancelled' | 'reported'
export type ManualOutcome = Extract<PaymentStatus, 'reported' | 'unknown'>
export type BatchStatus = 'submitted' | 'executed' | 'partial' | 'failed' | 'unknown'
// Jinius Remittance stage of a batch (Jinius API Technical Guide): file status, then payment status
export type JiniusStatus = 'Processing' | 'ValidationSuccessful' | 'Submitted' | 'ValidationFailed' | 'Failed'
  | 'PendingApproval' | 'Paid' | 'RejectedByUser' | 'DocumentValidationFailed' | 'Expired'
export type PayResponseStatus = 'submitted' | 'unknown' | 'rejected'

export interface Invoice {
  id: string
  supplier: string
  invoice_no: string
  /** What Herkos pays: invoice total less earlier partial payments. */
  amount: number
  execution_origin?: Origin | null
  revision?: string
  remittance_problem?: string | null
  currency?: string
  due_date?: string | null
  original_invoice_id?: string | null
  manual_details_available?: boolean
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
  pdf_url?: string | null   // the invoice's own PDF, served by the backend; null for Jinius invoices
}

export interface Day {
  channel_origin?: Origin
  demo?: { enabled: boolean; simulate_timeout: boolean }
  jinius_origin?: Origin
  pay_day: string
  summary: { green: number; yellow: number; red: number; checks: number; stopped_amount: number; stopped_by_currency?: Record<string, number> }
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

export interface Reconciliation {
  origin: BankStatement['origin']
  summary: Record<'matched' | 'ambiguous' | 'unmatched', number>
  unexplained_debits: number
  items: { id: string; invoice_no: string; payment_status: PaymentStatus
    match: keyof Reconciliation['summary']; date: string | null; execution_origin?: Origin | null; alert: boolean }[]
}

/** Result of the demo control "Simulate API round-trip": invented answers, no external call. */
export interface SimulationReport {
  ok: boolean
  checks: { name: string; ok: boolean; detail: string }[]
  calls: number
}

export interface GuardApi {
  getDay(): Promise<Day>
  reloadInvoices(): Promise<Day>
  confirm(id: string): Promise<Invoice>
  cancel(id: string): Promise<Invoice>
  getManualDetails(id: string, revision: string): Promise<{ iban: string }>
  recordManualPayment(id: string, revision: string, outcome: ManualOutcome): Promise<Invoice>
  resetDemo(): Promise<void>
  simulateTimeout(on: boolean): Promise<void>
  simulateApi(): Promise<SimulationReport>
  pay(ids: string[], requestId: string, revisions?: Record<string, string>): Promise<PayResponse>
  payLookup(requestId: string): Promise<PayResponse>
  batchStatus(id: string): Promise<{ unpaid_ids?: string[]; status: BatchStatus; jinius_status?: JiniusStatus | null; jinius_errors?: string[] }>
  getLog(): Promise<LogEntry[]>
  getBalance(): Promise<{ origin: BankStatement['origin']; rows: { type: string | null; amount: string | number | null; currency: string | null }[] }>
  getReconciliation(): Promise<Reconciliation>
  getStatement(): Promise<BankStatement>
}
