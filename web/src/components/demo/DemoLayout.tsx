import type { ReactNode } from 'react'
import { ArrowLeft, ArrowRight } from 'lucide-react'
import { Button } from '@/components/ui/button'

export function DemoLayout({ screen, children }: { screen: 'email' | 'vop'; children: ReactNode }) {
  const showingEmail = screen === 'email'

  return (
    <div className="flex min-h-screen flex-col">
      <nav aria-label="Demonstration navigation" className="border-b bg-surface">
        <div className="mx-auto flex max-w-4xl flex-wrap items-center justify-between gap-2 px-5 py-3 sm:px-8">
          <Button asChild size="sm" variant="ghost">
            <a href="/"><ArrowLeft aria-hidden="true" />Back to dashboard</a>
          </Button>
          <Button asChild size="sm" variant="outline">
            <a href={showingEmail ? '/?screen=vop' : '/?screen=email'}>
              {showingEmail ? 'View payee check' : 'View demo email'}<ArrowRight aria-hidden="true" />
            </a>
          </Button>
        </div>
      </nav>
      <main className="mx-auto grid w-full max-w-4xl flex-1 content-center px-5 py-10 sm:px-8 sm:py-16">
        {children}
      </main>
    </div>
  )
}
