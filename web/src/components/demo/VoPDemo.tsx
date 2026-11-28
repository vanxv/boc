import { useState } from 'react'
import { TriangleAlert } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DemoLayout } from './DemoLayout'

export function VoPDemo() {
  const [decision, setDecision] = useState<'continue' | 'cancel'>()

  return (
    <DemoLayout screen="vop">
      <Card className="space-y-6 p-6 shadow-none sm:p-10">
        <header>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Payee check</h1>
            <Badge variant="outline" className="bg-warning-background px-3 py-1 text-sm font-bold tracking-wide text-warning">MOCKUP</Badge>
          </div>
          <p className="mt-3 text-base text-muted-foreground sm:text-lg">
            Illustrative verification of payee scenario. Not an actual bank response.
          </p>
        </header>
        <div className="flex items-start gap-4 rounded-lg border bg-warning-background p-5">
          <TriangleAlert className="size-6 shrink-0 text-warning" aria-hidden="true" />
          <div>
            <h2 className="text-xl font-semibold text-warning">Close match</h2>
            <p className="mt-3 text-sm text-muted-foreground">Payee name</p>
            <p className="text-lg font-semibold sm:text-2xl">KYRIAKOU FRESH DAIRIES LTD</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <p className="text-lg font-medium sm:text-xl">Continue with this payment?</p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" onClick={() => setDecision('cancel')}>Cancel</Button>
            <Button type="button" onClick={() => setDecision('continue')}>Continue</Button>
          </div>
        </div>
        {decision && (
          <p role="status" className="rounded-md border bg-muted px-4 py-3 text-sm">
            {decision === 'continue' ? 'You chose Continue in the mockup.' : 'You chose Cancel in the mockup.'}
          </p>
        )}
      </Card>
    </DemoLayout>
  )
}
