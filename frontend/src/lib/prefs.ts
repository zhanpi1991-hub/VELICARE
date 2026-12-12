import { useCallback, useEffect, useState } from 'react'

/** Local-only privacy preferences. Stored in this browser; never sent to the server. */
export interface Prefs {
  hideAmounts: boolean
  saveReceiptsLocally: boolean
  reduceMotion: boolean
}

const KEY = 'veilcare.prefs'
const RECEIPTS_KEY = 'veilcare.receipts'
const DEFAULTS: Prefs = { hideAmounts: false, saveReceiptsLocally: false, reduceMotion: false }

export function loadPrefs(): Prefs {
  try {
    return { ...DEFAULTS, ...(JSON.parse(localStorage.getItem(KEY) ?? '{}') as Partial<Prefs>) }
  } catch {
    return DEFAULTS
  }
}

const listeners = new Set<(p: Prefs) => void>()

export function savePrefs(p: Prefs) {
  localStorage.setItem(KEY, JSON.stringify(p))
  document.documentElement.classList.toggle('reduce-motion', p.reduceMotion)
  listeners.forEach((l) => l(p))
}

export function usePrefs(): [Prefs, (patch: Partial<Prefs>) => void] {
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  useEffect(() => {
    listeners.add(setPrefs)
    return () => { listeners.delete(setPrefs) }
  }, [])
  const update = useCallback((patch: Partial<Prefs>) => savePrefs({ ...loadPrefs(), ...patch }), [])
  return [prefs, update]
}

export interface SavedReceipt {
  token: string
  campaign_title: string
  amount_zat: number
  simulated: boolean
  saved_at: string
}

export function loadReceipts(): SavedReceipt[] {
  try {
    return JSON.parse(localStorage.getItem(RECEIPTS_KEY) ?? '[]') as SavedReceipt[]
  } catch {
    return []
  }
}

export function addReceipt(r: SavedReceipt) {
  localStorage.setItem(RECEIPTS_KEY, JSON.stringify([r, ...loadReceipts()].slice(0, 50)))
}

export function clearReceipts() {
  localStorage.removeItem(RECEIPTS_KEY)
}
