import { CircleCheck, CirclePause, OctagonAlert } from 'lucide-react'
import type { Day } from '@/api/types'
import { Card } from './ui/card'

export const risk = {
  green: { label: 'Ready to pay', color: 'bg-success-background text-success', icon: CircleCheck },
  yellow: { label: 'Needs review', color: 'bg-warning-background text-warning', icon: CirclePause },
  red: { label: 'Stopped', color: 'bg-danger-background text-danger', icon: OctagonAlert },
} as const

export function PaymentSummary({ summary }: { summary: Day['summary'] }) {
  const descriptions = {
    green: `No signals in ${summary.checks} checks`,
    yellow: 'Confirm supplier details',
    red: 'Stopped before payment',
  }
  return <section aria-label="Risk summary" className="grid gap-4 sm:grid-cols-3">
    {(['green', 'yellow', 'red'] as const).map(level => {
      const { label, color, icon: Icon } = risk[level]
      return <Card key={level} className="p-5 shadow-none">
        <div className="flex items-center justify-between gap-2 font-semibold">
          {label}<span className={`rounded-md p-2 ${color}`}><Icon size={20} /></span>
        </div>
        <p className="text-4xl font-semibold tabular-nums">{summary[level]}</p>
        <p className="mt-2 text-sm text-muted-foreground">{descriptions[level]}</p>
      </Card>
    })}
  </section>
}
