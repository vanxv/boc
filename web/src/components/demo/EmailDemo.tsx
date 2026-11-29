import { useEffect, useState } from 'react'
import { FileText, Mail } from 'lucide-react'
import { USE_MOCK } from '@/api/client'
import { requestJson } from '@/api/http'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { DemoLayout } from './DemoLayout'

interface DemoEmail {
  id: string
  from: string
  subject: string
  body: string
}

// The forged Kyriakou invoice attached to this email (data/fixtures/invoices_today.json)
const ATTACHED_INVOICE = 'PDF-1'

export function EmailDemo() {
  const [email, setEmail] = useState<DemoEmail | null>()

  useEffect(() => {
    let active = true

    requestJson<DemoEmail[]>('/mock/emails.json')
      .then((messages) => {
        if (active) setEmail(messages.find(({ id }) => id === 'E-1') ?? null)
      })
      .catch(() => {
        if (active) setEmail(null)
      })

    return () => { active = false }
  }, [])

  return (
    <DemoLayout screen="email">
      <Card className="overflow-hidden shadow-none">
        <div className="flex items-center justify-between border-b bg-muted px-6 py-4 sm:px-10">
          <Mail className="size-6 text-primary" aria-hidden="true" />
          <Badge variant="outline" className="bg-warning-background px-3 py-1 text-sm font-bold tracking-wide text-warning">DEMO EMAIL</Badge>
        </div>
        {email ? (
          <article aria-labelledby="email-subject">
            <header className="border-b px-6 py-7 sm:px-10">
              <h1 id="email-subject" className="text-3xl font-semibold tracking-tight sm:text-4xl">{email.subject}</h1>
              <p className="mt-4 text-base wrap-anywhere text-muted-foreground sm:text-lg">
                From <span className="font-medium text-foreground">{email.from}</span>
              </p>
            </header>
            <div className="space-y-8 px-6 py-8 sm:px-10">
              <p className="max-w-prose text-lg leading-relaxed whitespace-pre-wrap sm:text-2xl">{email.body}</p>
              {USE_MOCK ? (
                <div className="inline-flex max-w-full items-center gap-3 rounded-lg border bg-background px-4 py-3">
                  <FileText className="size-6 shrink-0 text-primary" aria-hidden="true" />
                  <div>
                    <p className="font-semibold">INV-K-0471.pdf</p>
                    <p className="text-sm text-muted-foreground">Illustrative attachment</p>
                  </div>
                </div>
              ) : (
                <a href={`/api/invoices/${ATTACHED_INVOICE}/pdf`} target="_blank" rel="noopener noreferrer"
                  className="inline-flex max-w-full items-center gap-3 rounded-lg border bg-background px-4 py-3 hover:bg-muted focus-visible:outline-2 focus-visible:outline-primary">
                  <FileText className="size-6 shrink-0 text-primary" aria-hidden="true" />
                  <span>
                    <span className="block font-semibold">INV-K-0471.pdf</span>
                    <span className="block text-sm text-muted-foreground">Synthetic invoice · open the PDF</span>
                  </span>
                </a>
              )}
            </div>
          </article>
        ) : (
          <p role="status" className="px-6 py-8 text-lg text-muted-foreground sm:px-10">
            {email === null ? 'The demo email could not be loaded.' : 'Loading demo email…'}
          </p>
        )}
      </Card>
    </DemoLayout>
  )
}
