import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { USE_MOCK } from './api/client'
import './index.css'

async function openDashboard() {
  const login = new URLSearchParams(location.hash.slice(1)).get('login')
  if (!USE_MOCK && login) {
    history.replaceState(null, '', location.pathname + location.search)
    const response = await fetch('/local-session', { method: 'POST', headers: { 'X-Guard-Login': login } })
    if (!response.ok) throw new Error('Local session unavailable')
  }
  createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
}

void openDashboard().catch(() => {
  createRoot(document.getElementById('root')!).render(<p role="alert">Could not open the local session. Restart Herkos and open the new dashboard link from its console.</p>)
})
