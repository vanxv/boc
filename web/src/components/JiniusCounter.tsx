import { Copy } from 'lucide-react'
import { toast } from 'sonner'
import type { Day, Origin } from '@/api/types'
import { Button } from './ui/button'
import { Card } from './ui/card'

const inviteLink = 'https://business.jinius.com.cy/'

export function JiniusCounter({ counter: { outside, total }, source, count }: { counter: Day['jinius_counter']; source?: Origin; count: number }) {
  const connected = total - outside
  const connectedPercent = total > 0 ? (connected / total) * 100 : 0

  async function copyInviteLink() {
    try {
      await navigator.clipboard.writeText(inviteLink)
      toast.success('Invite link copied')
    } catch {
      toast.error('Could not copy the invite link. Check your browser’s clipboard permissions and try again.')
    }
  }

  return (
    <Card className="space-y-3 p-5 shadow-none">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{outside} of {total} suppliers are not on Jinius</h2>
          <p className="mt-1 text-sm text-muted-foreground">{count} Jinius invoices{source && ' · ' + source}</p>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={copyInviteLink}>
          <Copy aria-hidden="true" />Copy invite link
        </Button>
      </div>
      <div>
        <div role="meter" aria-label="Suppliers on Jinius" aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={connectedPercent} aria-valuetext={`${connected} of ${total} suppliers on Jinius`}
          className="h-2 overflow-hidden rounded-full bg-muted">
          <div className="h-full rounded-full bg-primary" style={{ width: `${connectedPercent}%` }} />
        </div>
        <div className="mt-2 flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs text-muted-foreground tabular-nums">
          <span><strong className="text-primary">{connected}</strong> on Jinius</span>
          <span><strong className="text-foreground">{outside}</strong> not on Jinius</span>
        </div>
      </div>
    </Card>
  )
}
