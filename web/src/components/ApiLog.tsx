import { useEffect, useRef, useState } from 'react'
import { Activity } from 'lucide-react'
import { api } from '@/api/client'
import type { LogEntry } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { cn } from '@/lib/utils'

const origins = [
  { id: 'LIVE', label: 'Live', description: 'External API call', tone: 'bg-success-background text-success' },
  { id: 'REPLAY', label: 'Replay', description: 'Recorded response', tone: 'bg-muted text-foreground' },
  { id: 'MOCK', label: 'Mock', description: 'Simulated response', tone: 'bg-warning-background text-warning' },
  { id: 'FIXTURE', label: 'Fixture', description: 'Local prepared data', tone: 'bg-muted text-muted-foreground' },
] as const

// The demo runs in Nicosia: show Cyprus time whatever the laptop's time zone is.
const timeFormat = new Intl.DateTimeFormat('en-GB', { timeStyle: 'medium', timeZone: 'Europe/Nicosia' })

// Repeated calls (status polling while a payment is processed) become one row "×N", so they do not
// push the Jinius and Bank of Cyprus calls out of the feed. Live polling alternates two endpoints
// (file status, payment statuses), so a call joins its group when that group is one of the last two.
// The server log stays complete.
function latestCalls(entries: LogEntry[]) {
  const occurrences = new Map<string, number>()
  const groups: { entry: LogEntry; timestamp: number; count: number; call: string }[] = []
  entries
    .map((entry) => ({ entry, timestamp: Date.parse(entry.ts) }))
    .sort((a, b) => b.timestamp - a.timestamp)
    .forEach(({ entry, timestamp }) => {
      const call = JSON.stringify([entry.service, entry.method, entry.path, entry.status, entry.origin])
      const recent = groups.slice(-2).find(g => g.call === call)
      if (recent) recent.count++
      else groups.push({ entry, timestamp, count: 1, call })
    })
  return groups.map(({ entry, timestamp, count }) => {
    const { ts, service, method, path, status, ms, origin } = entry
    const signature = JSON.stringify([ts, service, method, path, status, ms, origin, count])
    const occurrence = (occurrences.get(signature) ?? 0) + 1
    occurrences.set(signature, occurrence)
    return { entry, timestamp, count, key: `${signature}:${occurrence}` }
  })
}

export function ApiLog({ resetVersion }: { resetVersion: number }) {
  const [rows, setRows] = useState<ReturnType<typeof latestCalls>>()
  const [unavailable, setUnavailable] = useState(false)
  const [highlighted, setHighlighted] = useState<Set<string>>()
  const pendingRequest = useRef<Promise<LogEntry[]>>()

  useEffect(() => {
    let disposed = false
    let refreshing = false
    let previousKeys: Set<string> | undefined
    let highlightTimer: number | undefined
    let pollTimer: number | undefined

    async function refresh() {
      if (refreshing) return
      refreshing = true
      try {
        // Reuse the pending request when StrictMode restarts the effect.
        pendingRequest.current ??= api.getLog().finally(() => { pendingRequest.current = undefined })
        const entries = await pendingRequest.current
        if (disposed) return

        const nextRows = latestCalls(entries)
        const nextKeys = new Set(nextRows.map(({ key }) => key))
        const newKeys = previousKeys && new Set([...nextKeys].filter((key) => !previousKeys?.has(key)))
        previousKeys = nextKeys
        setRows(nextRows)
        setUnavailable(false)
        window.clearTimeout(highlightTimer)
        setHighlighted(newKeys)
        if (newKeys?.size) highlightTimer = window.setTimeout(() => setHighlighted(undefined), 1_000)
      } catch {
        if (!disposed) setUnavailable(true)
      } finally {
        refreshing = false
      }
    }

    async function startPolling() {
      if (resetVersion > 0 && pendingRequest.current) {
        // A pre-reset response belongs to the previous effect.
        await pendingRequest.current.catch(() => {})
      }
      if (disposed) return
      void refresh()
      pollTimer = window.setInterval(refresh, 2_000)
    }
    void startPolling()
    return () => {
      disposed = true
      window.clearInterval(pollTimer)
      window.clearTimeout(highlightTimer)
    }
  }, [resetVersion])

  const counts = { LIVE: 0, REPLAY: 0, MOCK: 0, FIXTURE: 0 }
  for (const { entry, count } of rows ?? []) counts[entry.origin] += count

  return (
    <aside aria-labelledby="activity-heading" className="min-w-0 xl:sticky xl:top-4">
      <Card className="flex max-h-[70dvh] min-w-0 xl:max-h-[calc(100dvh-2rem)] flex-col overflow-hidden shadow-none">
        <h2 id="activity-heading" className="flex shrink-0 items-center gap-2 border-b px-5 py-4 text-lg font-semibold">
          <Activity size={19} aria-hidden="true" />Integration activity
        </h2>
        {unavailable && (
          <p role="status" className="shrink-0 border-b bg-warning-background px-5 py-3 text-sm text-warning">
            Activity feed unavailable — retrying
          </p>
        )}
        {rows?.length ? (
          <ScrollArea className="grid min-h-0 grid-rows-[minmax(0,1fr)] [&_[data-radix-scroll-area-viewport]]:h-auto [&_[data-radix-scroll-area-viewport]]:overscroll-contain [&_[data-radix-scroll-area-viewport]>div]:block!">
            <ol className="divide-y">
              {rows.map(({ entry, timestamp, count, key }) => {
                const { ts, service, method, path, status, ms, origin } = entry
                const source = origins.find(({ id }) => id === origin)
                return (
                  <li key={key} className={cn('space-y-1.5 px-5 py-3', highlighted?.has(key) && 'bg-muted')}>
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-sm font-semibold">{service === 'BoC' ? 'Bank of Cyprus' : service}</span>
                      <time dateTime={ts} title="Cyprus time" className="text-sm leading-5 text-muted-foreground tabular-nums">
                        {Number.isNaN(timestamp) ? '—' : timeFormat.format(timestamp)}
                      </time>
                    </div>
                    <p className="text-sm leading-5 wrap-anywhere">
                      <span className="font-semibold">{method}</span>{' '}{path}
                    </p>
                    <div className="flex flex-wrap items-center gap-2 text-sm tabular-nums">
                      <span className={cn('font-semibold', status === 0 || status >= 500 ? 'text-danger' : status >= 400 ? 'text-warning' : status >= 200 && status < 300 ? 'text-success' : 'text-muted-foreground')}>
                        {status === 0 ? 'No response' : <><span className="sr-only">HTTP status </span>{status}</>}
                      </span>
                      <span className="text-muted-foreground">{ms} ms</span>
                      {count > 1 && <span className="text-muted-foreground" title={`${count} identical calls in a row`}>×{count}</span>}
                      <Badge variant="outline" className={cn('ml-auto px-2', source?.tone)} title={source?.description}>
                        {origin}
                      </Badge>
                    </div>
                  </li>
                )
              })}
            </ol>
          </ScrollArea>
        ) : !unavailable && (
          <p role="status" className="px-5 py-6 text-sm text-muted-foreground">
            {rows ? 'No integration activity yet.' : 'Loading integration activity…'}
          </p>
        )}
        <ul aria-label="Activity counts by origin" className="grid shrink-0 grid-cols-2 gap-x-3 gap-y-1 border-t px-5 py-3 text-sm text-muted-foreground">
          {origins.map(({ id, label }) => (
            <li key={id} className="flex justify-between gap-1">
              {label} <span className="font-semibold text-foreground tabular-nums">{counts[id]}</span>
            </li>
          ))}
        </ul>
      </Card>
    </aside>
  )
}
