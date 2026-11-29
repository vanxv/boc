import { useCallback, useEffect, useRef, useState } from 'react'
import { api, USE_MOCK } from '@/api/client'
import { ApiError } from '@/api/http'
import type { Day } from '@/api/types'

export function useDay() {
  const [snapshot, setSnapshot] = useState<{ day: Day; loadedAt: Date }>()
  const [unauthorized, setUnauthorized] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const mutating = useRef(false)
  const generation = useRef(0)

  function begin() {
    if (mutating.current || loadFailed) return false
    mutating.current = true
    generation.current++
    setBusy(true)
    return true
  }

  function end() {
    mutating.current = false
    setBusy(false)
  }

  const refreshDay = useCallback(async (reloadInvoices = false) => {
    const version = ++generation.current
    try {
      const day = reloadInvoices ? await api.reloadInvoices() : await api.getDay()
      if (version === generation.current) {
        setSnapshot({ day, loadedAt: new Date() })
        setUnauthorized(false)
        setLoadFailed(false)
      }
    } catch (error) {
      if (version === generation.current) {
        setUnauthorized(error instanceof ApiError && error.status === 401)
        setLoadFailed(true)
      }
      throw error
    }
  }, [])

  useEffect(() => {
    let loading = false
    async function refresh() {
      if (loading || mutating.current) return
      loading = true
      try { await refreshDay() } catch { /* Offline state is set by refreshDay. */ }
      finally { loading = false }
    }
    void refresh()
    const timer = USE_MOCK ? undefined : window.setInterval(refresh, 5_000)
    return () => {
      generation.current++
      window.clearInterval(timer)
    }
  }, [refreshDay])

  return { snapshot, unauthorized, loadFailed, busy, begin, end, refreshDay }
}
