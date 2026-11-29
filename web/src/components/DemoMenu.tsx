import { useEffect, useRef, useState } from 'react'
import { Activity, CircleCheck, CircleX, Ellipsis, FlaskConical, Mail, RotateCcw, ShieldCheck, Timer, TimerOff } from 'lucide-react'
import { toast } from 'sonner'
import { api, USE_MOCK } from '@/api/client'
import { ApiError, NetworkError } from '@/api/http'
import type { SimulationReport } from '@/api/types'
import { Badge } from './ui/badge'
import { ApiLog } from './ApiLog'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from './ui/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from './ui/dropdown-menu'

interface DemoMenuProps {
  demo?: { enabled: boolean; simulate_timeout: boolean }
  beginCheck: () => boolean
  endCheck: () => void
  liveChannel: boolean
  disabled: boolean
  resetPending: boolean
  resetVersion: number
  onSimulateTimeout: (on: boolean) => Promise<boolean>
  onReset: () => Promise<boolean>
}

function wasRejected(error: unknown) {
  return error instanceof ApiError && (error.status === 403 || error.status === 404)
}

export function DemoMenu({ demo, liveChannel, disabled, beginCheck, endCheck, resetPending, resetVersion, onSimulateTimeout, onReset }: DemoMenuProps) {
  const [simulation, setSimulation] = useState<boolean>()
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [resetting, setResetting] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const openingDialog = useRef(false)
  const [diagnostics, setDiagnostics] = useState(false)
  const [report, setReport] = useState<SimulationReport>()
  const [simulating, setSimulating] = useState(false)

  useEffect(() => { setSimulation(demo?.simulate_timeout) }, [demo])

  async function simulateTimeout(on: boolean) {
    try {
      if (!await onSimulateTimeout(on)) {
        toast.error('A payment or demo update is in progress. Try again.')
        return
      }
      setSimulation(on)
      toast.success(on ? 'Timeout simulation enabled' : 'Timeout simulation disabled')
    } catch (error) {
      if (!wasRejected(error)) setSimulation(undefined)
      if (error instanceof ApiError && error.status === 403) {
        toast.error('Timeout simulation is available only in demo mode.')
      } else if (error instanceof ApiError && error.status === 404) {
        toast.error('The server does not support timeout simulation yet.')
      } else if (error instanceof NetworkError) {
        toast.error('Could not reach the server to confirm the timeout simulation change.')
      } else {
        toast.error('Could not change timeout simulation.')
      }
    }
  }

  async function simulateApi() {
    if (simulating || !beginCheck()) return
    setSimulating(true)
    try {
      setReport(await api.simulateApi())
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        toast.error('API simulation is available only in demo mode.')
      } else if (error instanceof ApiError && error.status === 404) {
        toast.error('The server does not support API simulation yet.')
      } else if (error instanceof NetworkError) {
        toast.error('Could not reach the server to run the API simulation.')
      } else {
        toast.error('API simulation failed.')
      }
    } finally {
      endCheck()
      setSimulating(false)
    }
  }

  async function resetDemo() {
    setResetting(true)
    try {
      if (!await onReset()) {
        toast.error('A payment or demo update is in progress. Try again.')
        return
      }
      setConfirmOpen(false)
      toast.success('Demo reset')
    } catch (error) {
      if (!wasRejected(error)) setSimulation(undefined)
      if (error instanceof ApiError && error.status === 403) {
        toast.error('Reset is available only in demo mode.')
      } else if (error instanceof ApiError && error.status === 404) {
        toast.error('The server does not support demo reset yet.')
      } else if (error instanceof NetworkError) {
        toast.error('Could not confirm the demo reset. Check your connection and try again.')
      } else {
        toast.error('Could not confirm the demo reset. Payment protection remains active.')
      }
      setConfirmOpen(false)
    } finally {
      setResetting(false)
    }
  }

  return (
    <>
      {simulation && !resetPending && (
        <Badge variant="outline" className="gap-1.5 rounded-md bg-warning-background px-2.5 py-1.5 text-warning" role="status">
          <Timer size={14} aria-hidden="true" />Timeout simulation active
        </Badge>
      )}
      {simulating && <span role="status">Checking integrations…</span>}
      <DropdownMenu modal={false}>
        <DropdownMenuTrigger asChild>
          <Button ref={trigger} type="button" variant="ghost" size="sm">
            <Ellipsis className="hidden sm:block" aria-hidden="true" />Tools
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-60" onCloseAutoFocus={event => {
          if (openingDialog.current) {
            event.preventDefault()
            openingDialog.current = false
          }
        }}>
          <DropdownMenuItem onSelect={() => {
            openingDialog.current = true
            setDiagnostics(true)
          }}>
            <Activity aria-hidden="true" />Diagnostics
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem asChild>
            <a href="/?screen=email"><Mail aria-hidden="true" />View demo email</a>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <a href="/?screen=vop"><ShieldCheck aria-hidden="true" />View payee check</a>
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={liveChannel || disabled || demo?.enabled === false || resetPending} onSelect={() => void simulateTimeout(true)}>
            <Timer aria-hidden="true" />Enable timeout simulation
          </DropdownMenuItem>
          <DropdownMenuItem disabled={liveChannel || disabled || demo?.enabled === false || resetPending} onSelect={() => void simulateTimeout(false)}>
            <TimerOff aria-hidden="true" />Disable timeout simulation
          </DropdownMenuItem>
          <DropdownMenuItem disabled={USE_MOCK || disabled || resetPending || !demo?.enabled || simulating} onSelect={() => void simulateApi()}>
            <FlaskConical aria-hidden="true" />{simulating ? 'Simulating API calls…' : USE_MOCK ? 'API self-check requires local server' : 'Simulate API round-trip'}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={liveChannel || disabled || demo?.enabled === false} onSelect={() => {
            openingDialog.current = true
            setConfirmOpen(true)
          }}>
            <RotateCcw aria-hidden="true" />Reset demo
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={diagnostics} onOpenChange={setDiagnostics}>
        <DialogContent className="max-w-2xl" onCloseAutoFocus={event => {
          event.preventDefault()
          trigger.current?.focus()
        }}>
          <DialogTitle>Diagnostics</DialogTitle>
          <DialogDescription>Recent calls to Jinius and Bank of Cyprus.</DialogDescription>
          <ApiLog resetVersion={resetVersion} />
        </DialogContent>
      </Dialog>
      <Dialog open={!!report} onOpenChange={open => { if (!open) setReport(undefined) }}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto" onCloseAutoFocus={event => {
          event.preventDefault()
          trigger.current?.focus()
        }}>
          <DialogTitle>API round-trip: {report?.ok ? 'all checks passed' : 'some checks failed'}</DialogTitle>
          <DialogDescription>
            Simulated answers in the Jinius and Bank of Cyprus formats. No external API was called and the demo
            day is unchanged. {report?.calls ?? 0} simulated calls are in the activity feed, labelled MOCK.
          </DialogDescription>
          <ul className="space-y-3 text-sm" aria-label="Simulation checks">
            {report?.checks.map(item => <li key={item.name} className="flex gap-2">
              {item.ok
                ? <CircleCheck size={18} className="mt-0.5 shrink-0 text-success" aria-label="passed" />
                : <CircleX size={18} className="mt-0.5 shrink-0 text-danger" aria-label="failed" />}
              <div><p className="font-medium">{item.name}</p><p className="text-muted-foreground">{item.detail}</p></div>
            </li>)}
          </ul>
          <DialogFooter><Button type="button" onClick={() => setReport(undefined)}>Close</Button></DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={confirmOpen} onOpenChange={open => { if (!resetting) setConfirmOpen(open) }}>
        <DialogContent onCloseAutoFocus={event => {
          event.preventDefault()
          trigger.current?.focus()
        }}>
          <DialogTitle>Reset demo?</DialogTitle>
          <DialogDescription>Reset the payment day to its initial state? All demonstration changes will be lost.</DialogDescription>
          <DialogFooter className="gap-2 sm:space-x-0">
            <Button type="button" variant="outline" disabled={resetting} onClick={() => setConfirmOpen(false)}>Cancel</Button>
            <Button type="button" variant="destructive" disabled={disabled || resetting} onClick={() => void resetDemo()}>
              {resetting ? 'Resetting…' : 'Reset demo'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
