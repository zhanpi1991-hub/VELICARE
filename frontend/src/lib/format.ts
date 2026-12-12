import type { Category } from './types'

export const ZAT = 100_000_000

export function formatZec(zat: number): string {
  const v = zat / ZAT
  return v.toLocaleString('en-US', { maximumFractionDigits: 8 })
}

export function parseZecToZat(input: string): number | null {
  const s = input.trim()
  if (!/^\d+(\.\d{1,8})?$/.test(s)) return null
  const [whole, frac = ''] = s.split('.')
  const zat = Number(whole) * ZAT + Number(frac.padEnd(8, '0'))
  return Number.isSafeInteger(zat) && zat > 0 ? zat : null
}

export const CATEGORY_LABEL: Record<Category, string> = {
  medical_aid: 'Medical aid',
  education: 'Education',
  clean_water: 'Clean water',
  disaster_relief: 'Disaster relief',
  environment: 'Environment',
  humanitarian: 'Humanitarian',
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00Z` : iso)
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })
}

export function shorten(text: string, head = 10, tail = 8): string {
  return text.length <= head + tail + 1 ? text : `${text.slice(0, head)}…${text.slice(-tail)}`
}
