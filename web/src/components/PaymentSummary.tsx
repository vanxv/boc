import { CircleCheck, CirclePause, OctagonAlert } from 'lucide-react'
import type { Day } from '@/api/types'
import { formatAmount } from '@/lib/utils'

export const risk = {
  green: { label: 'Ready to pay', color: 'bg-success-background text-success', ink: 'text-success', icon: CircleCheck },
  yellow: { label: 'Needs review', color: 'bg-warning-background text-warning', ink: 'text-warning', icon: CirclePause },
  red: { label: 'Stopped', color: 'bg-danger-background text-danger', ink: 'text-danger', icon: OctagonAlert },
} as const

export function PaymentSummary({ summary }: { summary: Day['summary'] }) {
  const descriptions = {
    green: `No signals in ${summary.checks} checks`,
    yellow: 'Confirm supplier details',
    red: 'Stopped before payment',
  }
  return <section aria-label="Risk summary" className="border-y py-1">
    <div className="grid divide-y sm:grid-cols-3 sm:divide-x sm:divide-y-0">
      {(['green', 'yellow', 'red'] as const).map(level => {
        const { label, icon: Icon } = risk[level]
        return <div key={level} className="grid grid-cols-[auto_1fr] items-center gap-x-3 px-4 py-3 sm:first:pl-0">
          <p className="row-span-2 text-3xl font-semibold tabular-nums">{summary[level]}</p>
          <div className="flex items-center gap-1.5 font-semibold">
            <Icon aria-hidden="true" size={17} className={risk[level].ink} />{label}
          </div>
          <p className="text-sm text-muted-foreground">{descriptions[level]}</p>
        </div>
      })}
    </div>
    {(Object.keys(summary.stopped_by_currency ?? {}).length > 0 || summary.stopped_amount > 0) && <p className="flex items-center gap-1.5 border-t py-2 text-sm font-semibold">
      <OctagonAlert aria-hidden="true" size={15} className="text-danger" />
      Stopped today: <span className="tabular-nums text-danger">{Object.entries(summary.stopped_by_currency ?? { EUR: summary.stopped_amount }).map(([currency, value]) => formatAmount(value, currency)).join(' · ')}</span>
    </p>}
  </section>
}
