import { formatZec } from '../lib/format'
import { usePrefs } from '../lib/prefs'
import type { Progress } from '../lib/types'

/** Progress bar that keeps real testnet confirmations and simulated amounts visually separate. */
export function ProgressBlock({ p }: { p: Progress }) {
  const [prefs] = usePrefs()
  const goal = p.goal_zat ?? 0
  const pct = (v: number) => (goal ? Math.min(100, (v / goal) * 100) : 0)
  const testnetPct = pct(p.confirmed_testnet_zat)
  const simPct = Math.min(100 - testnetPct, pct(p.simulated_zat))
  const amt = (z: number) => (prefs.hideAmounts ? '•••' : formatZec(z))
  return (
    <div>
      <div className="flex h-3 overflow-hidden rounded-full bg-ink-800" role="img"
        aria-label={`${amt(p.confirmed_testnet_zat)} TAZ confirmed on testnet and ${amt(p.simulated_zat)} TAZ simulated of ${amt(goal)} TAZ goal`}>
        <div className="bg-glow-400" style={{ width: `${testnetPct}%` }} />
        <div className="bg-[repeating-linear-gradient(135deg,var(--color-veil-500)_0_6px,var(--color-veil-700)_6px_12px)]" style={{ width: `${simPct}%` }} />
      </div>
      <dl className="mt-4 grid grid-cols-3 gap-3 text-sm">
        <div>
          <dt className="flex items-center gap-1.5 text-mist-400"><span className="size-2 rounded-full bg-glow-400" />Testnet confirmed</dt>
          <dd className="mt-0.5 font-semibold text-mist-100">{amt(p.confirmed_testnet_zat)} TAZ <span className="font-normal text-mist-400">({p.confirmed_testnet_count})</span></dd>
        </div>
        <div>
          <dt className="flex items-center gap-1.5 text-mist-400"><span className="size-2 rounded-full bg-veil-500" />Simulated</dt>
          <dd className="mt-0.5 font-semibold text-mist-100">{amt(p.simulated_zat)} TAZ <span className="font-normal text-mist-400">({p.simulated_count})</span></dd>
        </div>
        <div>
          <dt className="text-mist-400">Demo goal</dt>
          <dd className="mt-0.5 font-semibold text-mist-100">{amt(goal)} TAZ</dd>
        </div>
      </dl>
      <p className="mt-3 text-xs text-mist-400">TAZ is Zcash testnet currency and has no monetary value. Simulated amounts involve no blockchain transaction.</p>
    </div>
  )
}
