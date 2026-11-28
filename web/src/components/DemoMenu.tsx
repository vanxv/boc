import { useEffect, useRef, useState } from 'react'
import { Ellipsis, Mail, RotateCcw, ShieldCheck, Timer, TimerOff } from 'lucide-react'
import { toast } from 'sonner'
import { USE_MOCK } from '@/api/client'
import { ApiError, NetworkError } from '@/api/http'
import { getMockTimeoutSimulation } from '@/api/mock'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from './ui/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from './ui/dropdown-menu'

interface DemoMenuProps {
  disabled: boolean
  resetPending: boolean
  onSimulateTimeout: (on: boolean) => Promise<boolean>
  onReset: () => Promise<boolean>
}

function wasRejected(error: unknown) {
  return error instanceof ApiError && (error.status === 403 || error.status === 404)
}

export function DemoMenu({ disabled, resetPending, onSimulateTimeout, onReset }: DemoMenuProps) {
  const [simulation, setSimulation] = useState<boolean>()
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [resetting, setResetting] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const openingReset = useRef(false)

  useEffect(() => {
    if (!USE_MOCK) return
    let active = true
    void getMockTimeoutSimulation().then(on => {
      if (active) setSimulation(on)
    }).catch(() => {})
    return () => { active = false }
  }, [])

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

  async function resetDemo() {
    setResetting(true)
    try {
      if (!await onReset()) {
        toast.error('A payment or demo update is in progress. Try again.')
        return
      }
      setSimulation(USE_MOCK ? await getMockTimeoutSimulation().catch(() => undefined) : undefined)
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
      <DropdownMenu modal={false}>
        <DropdownMenuTrigger asChild>
          <Button ref={trigger} type="button" variant="outline" size="sm" aria-label="Demo controls" title="Demo controls">
            <Ellipsis aria-hidden="true" /><span className="hidden sm:inline">Demo controls</span>
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-60" onCloseAutoFocus={event => {
          if (openingReset.current) {
            event.preventDefault()
            openingReset.current = false
          }
        }}>
          <DropdownMenuItem asChild>
            <a href="/?screen=email"><Mail aria-hidden="true" />View demo email</a>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <a href="/?screen=vop"><ShieldCheck aria-hidden="true" />View payee check</a>
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={disabled || resetPending} onSelect={() => void simulateTimeout(true)}>
            <Timer aria-hidden="true" />Enable timeout simulation
          </DropdownMenuItem>
          <DropdownMenuItem disabled={disabled || resetPending} onSelect={() => void simulateTimeout(false)}>
            <TimerOff aria-hidden="true" />Disable timeout simulation
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={disabled} onSelect={() => {
            openingReset.current = true
            setConfirmOpen(true)
          }}>
            <RotateCcw aria-hidden="true" />Reset demo
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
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
