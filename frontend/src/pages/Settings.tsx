import { Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Button, Card, EmptyState, PageHeader } from '../components/ui'
import { formatDate, formatZec } from '../lib/format'
import { clearReceipts, loadReceipts, usePrefs, type Prefs } from '../lib/prefs'
import { clearCredential, deleteHolderKey, loadCredential } from '../lib/veilid'

const TOGGLES: { key: keyof Prefs; title: string; text: string }[] = [
  { key: 'hideAmounts', title: 'Hide amounts on screen', text: 'Masks donation amounts in progress bars — useful when sharing your screen.' },
  { key: 'saveReceiptsLocally', title: 'Offer to save receipts in this browser', text: 'Off by default. When on, you can keep receipt codes in local storage on this device only.' },
  { key: 'reduceMotion', title: 'Reduce motion', text: 'Disables animations in addition to your operating-system preference.' },
]

export default function Settings() {
  const [prefs, update] = usePrefs()
  const [receipts, setReceipts] = useState(loadReceipts)
  const [hasCred, setHasCred] = useState(!!loadCredential())
  const [msg, setMsg] = useState<string | null>(null)

  return (
    <div className="max-w-4xl">
      <PageHeader eyebrow="Privacy settings" title="Your data stays on your device">
        VEILCARE has no accounts, no analytics, no tracking cookies and no third-party scripts or fonts. These settings are
        stored only in this browser.
      </PageHeader>

      <Card className="divide-y divide-ink-700">
        {TOGGLES.map((t) => (
          <label key={t.key} className="flex cursor-pointer items-start justify-between gap-6 p-5">
            <span>
              <span className="block font-semibold text-mist-100">{t.title}</span>
              <span className="mt-0.5 block text-sm text-mist-400">{t.text}</span>
            </span>
            <input type="checkbox" role="switch" className="peer sr-only" checked={prefs[t.key]} onChange={(e) => update({ [t.key]: e.target.checked })} />
            <span aria-hidden className={`relative mt-1 h-6 w-11 shrink-0 rounded-full transition-colors peer-focus-visible:outline-2 peer-focus-visible:outline-glow-400 ${prefs[t.key] ? 'bg-veil-500' : 'bg-ink-600'}`}>
              <span className={`absolute top-0.5 size-5 rounded-full bg-white transition-transform ${prefs[t.key] ? 'translate-x-5' : 'translate-x-0.5'}`} />
            </span>
          </label>
        ))}
      </Card>

      <section className="mt-10">
        <h2 className="font-display text-2xl">Saved receipts</h2>
        {receipts.length === 0 ? (
          <div className="mt-4"><EmptyState title="No receipts saved on this device">Receipt codes are shown once after donating. Turn on local saving above if you want to keep them here.</EmptyState></div>
        ) : (
          <Card className="mt-4 divide-y divide-ink-700">
            {receipts.map((r) => (
              <div key={r.token} className="flex flex-wrap items-center justify-between gap-2 p-4 text-sm">
                <span className="text-mist-100">{r.campaign_title}{r.simulated && <span className="ml-2 text-veil-300">simulated</span>}</span>
                <span className="text-mist-400">{formatZec(r.amount_zat)} TAZ · {formatDate(r.saved_at)} · <span className="font-mono">{r.token.slice(0, 8)}…</span></span>
              </div>
            ))}
          </Card>
        )}
      </section>

      <section className="mt-10">
        <h2 className="font-display text-2xl">Erase local data</h2>
        <Card className="mt-4 flex flex-wrap gap-3 p-5">
          <Button variant="danger" disabled={receipts.length === 0} onClick={() => { clearReceipts(); setReceipts([]); setMsg('Saved receipts erased.') }}>
            <Trash2 className="size-4" /> Erase receipts
          </Button>
          <Button variant="danger" disabled={!hasCred} onClick={async () => { clearCredential(); await deleteHolderKey(); setHasCred(false); setMsg('VEIL ID credential and device key erased.') }}>
            <Trash2 className="size-4" /> Erase VEIL ID
          </Button>
          <p className="w-full text-sm text-ok-400" aria-live="polite">{msg}</p>
        </Card>
      </section>
    </div>
  )
}
