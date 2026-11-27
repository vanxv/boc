import { useEffect, useState } from 'react'
import { Building2, CalendarDays, ShieldCheck } from 'lucide-react'
import { api, USE_MOCK } from '@/api/client'
import type { Day } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'

export default function App() {
  const [snapshot, setSnapshot] = useState<{ day: Day; loadedAt: Date }>()
  const [loadFailed, setLoadFailed] = useState(false)

  useEffect(() => {
    let active = true
    let loading = false

    async function refresh() {
      if (loading) return
      loading = true
      try {
        const day = await api.getDay()
        if (active) {
          setSnapshot({ day, loadedAt: new Date() })
          setLoadFailed(false)
        }
      } catch {
        if (active) setLoadFailed(true)
      } finally {
        loading = false
      }
    }

    void refresh()
    const timer = USE_MOCK ? undefined : window.setInterval(refresh, 5_000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [])

  const day = snapshot?.day
  const suppliers = [...new Set(day?.invoices.map(({ supplier }) => supplier))]

  return (
    <>
      <header className="border-b bg-surface">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-5 px-6 py-7">
          <div className="flex items-center gap-4">
            <span className="grid size-12 shrink-0 place-items-center rounded-lg bg-primary text-primary-foreground">
              <ShieldCheck className="size-7" aria-hidden="true" />
            </span>
            <h1 className="text-3xl font-semibold tracking-tight">Jinius Guard</h1>
          </div>
          {USE_MOCK && (
            <Badge variant="outline" className="rounded-md border-warning/25 bg-warning-background px-3 py-1.5 text-sm font-bold tracking-wider text-warning">
              DEMO DATA
            </Badge>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10 md:py-14">
        {loadFailed && (
          <div role="alert" className="mb-6 rounded-lg border border-warning/25 bg-warning-background px-5 py-4 text-warning">
            {USE_MOCK ? 'Could not load demo data' : 'Server offline — data may be out of date'}
            {snapshot && (
              <p className="mt-1 text-sm">
                Last updated <time dateTime={snapshot.loadedAt.toISOString()}>{snapshot.loadedAt.toLocaleString('en-GB')}</time>
              </p>
            )}
          </div>
        )}

        {day && (
          <div className="mb-6 flex items-center gap-3 text-lg font-medium">
            <CalendarDays className="size-5 text-primary" aria-hidden="true" />
            <p>Payment day <time dateTime={day.pay_day} className="ml-1 font-semibold tabular-nums">{day.pay_day}</time></p>
          </div>
        )}

        <Card className="overflow-hidden shadow-none">
          <section aria-labelledby="suppliers-heading">
            <div className="flex flex-wrap items-baseline justify-between gap-2 border-b px-6 py-5">
              <h2 id="suppliers-heading" className="text-2xl font-semibold tracking-tight">Suppliers</h2>
              {day && (
                <p className="text-sm font-medium text-muted-foreground">
                  {suppliers.length} {suppliers.length === 1 ? 'supplier' : 'suppliers'}
                </p>
              )}
            </div>
            {suppliers.length > 0 ? (
              <ul className="divide-y">
                {suppliers.map((supplier) => (
                  <li key={supplier} className="flex items-center gap-4 px-6 py-4 text-lg font-medium">
                    <span className="grid size-9 shrink-0 place-items-center rounded-md bg-muted text-primary">
                      <Building2 className="size-5" aria-hidden="true" />
                    </span>
                    {supplier}
                  </li>
                ))}
              </ul>
            ) : (
              <p role="status" className="px-6 py-6 text-muted-foreground">
                {day ? 'No suppliers for this payment day.' : loadFailed ? 'Supplier data is unavailable.' : 'Loading suppliers…'}
              </p>
            )}
          </section>
        </Card>
      </main>
    </>
  )
}
