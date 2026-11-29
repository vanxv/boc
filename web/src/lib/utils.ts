import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function formatAmount(amount: number, currency: string | null = 'EUR') {
  if (!currency || !/^[A-Z]{3}$/.test(currency)) return amount.toLocaleString('en-IE') + ' (currency unavailable)'
  return new Intl.NumberFormat('en-IE', { style: 'currency', currency }).format(amount)
}
