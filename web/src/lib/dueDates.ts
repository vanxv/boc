const cyprusDate = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Europe/Nicosia', year: 'numeric', month: '2-digit', day: '2-digit',
})

export const dueDateFormat = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
})

export function thisWeek(now = new Date()) {
  const parts = cyprusDate.formatToParts(now)
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find(p => p.type === type)?.value
  const today = `${part('year')}-${part('month')}-${part('day')}`
  const sunday = new Date(today)
  sunday.setUTCDate(sunday.getUTCDate() + (7 - sunday.getUTCDay()) % 7)
  return { today, end: sunday.toISOString().slice(0, 10) }
}
