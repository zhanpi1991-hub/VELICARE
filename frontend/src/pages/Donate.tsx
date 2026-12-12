import { ArrowLeft, Check, CheckCircle2, Copy, FlaskConical, KeyRound, Lock, Radio, Timer } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { QRCode } from '../components/QRCode'
import { Button, Card, ErrorState, Loading, Notice, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { formatDateTime, formatZec, parseZecToZat, shorten } from '../lib/format'
import { addReceipt, usePrefs } from '../lib/prefs'
import type { DonationIntent, DonationIntentCreated, PaymentMode } from '../lib/types'

const PRESETS = ['0.05', '0.1', '0.25', '0.5']

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false)
  return (
    <Button variant="secondary" type="button" onClick={() => {
      navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) })
    }}>
      {done ? <Check className="size-4 text-ok-400" /> : <Copy className="size-4" />} {done ? 'Copied' : label}
    </Button>
  )
}

export default function Donate() {
  const { id = '' } = useParams()
  const campaign = useAsync(() => api.campaign(id), [id])
  const config = useAsync(() => api.paymentConfig(), [])
  const [prefs] = usePrefs()

  const [amount, setAmount] = useState('0.1')
  const [mode, setMode] = useState<PaymentMode>('simulated')
  const [created, setCreated] = useState<DonationIntentCreated | null>(null)
  const [intent, setIntent] = useState<DonationIntent | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [receiptSaved, setReceiptSaved] = useState(false)

  useEffect(() => {
    if (config.data?.testnet_enabled) setMode('testnet_manual')
  }, [config.data?.testnet_enabled])

  // Poll status for testnet intents while awaiting payment.
  useEffect(() => {
    if (!intent || intent.mode !== 'testnet_manual' || intent.status !== 'awaiting_payment') return
    const t = setInterval(() => api.intent(intent.id).then(setIntent).catch(() => undefined), 8000)
    return () => clearInterval(t)
  }, [intent])

  if (campaign.loading || config.loading) return <Loading label="Preparing donation" />
  if (campaign.error || !campaign.data) return <ErrorState message={campaign.error ?? 'Not found'} onRetry={campaign.reload} />
  const c = campaign.data
  if (!c.accepts_veilcare_donations) {
    return (
      <div className="max-w-2xl">
        <ErrorState message="This listing does not accept donations through VEILCARE. Please use the organization's official website." />
        <Link to={`/campaigns/${c.id}`} className="mt-6 inline-block text-glow-300">← Back to listing</Link>
      </div>
    )
  }

  const zat = parseZecToZat(amount)

  async function start() {
    if (!zat) return
    setBusy(true); setErr(null)
    try {
      const r = await api.createIntent(c.id, zat, mode)
      setCreated(r); setIntent(r)
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }

  async function simulate() {
    if (!intent) return
    setBusy(true); setErr(null)
    try { setIntent(await api.simulateConfirm(intent.id)) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }

  const step = !created ? 1 : intent?.status === 'confirmed' ? 3 : 2

  return (
    <div className="animate-rise mx-auto max-w-4xl">
      <Link to={`/campaigns/${c.id}`} className="mb-8 inline-flex items-center gap-1.5 text-sm text-mist-300 hover:text-mist-100">
        <ArrowLeft className="size-4" /> {c.title}
      </Link>
      <p className="eyebrow">Private donation · Zcash testnet</p>
      <h1 className="mt-3 font-display text-4xl font-medium">Give without being watched</h1>

      <ol className="mt-8 grid grid-cols-3 gap-2 text-xs sm:text-sm" aria-label="Donation steps">
        {['Choose amount', 'Pay from your wallet', 'Keep your receipt'].map((s, i) => (
          <li key={s} aria-current={step === i + 1 ? 'step' : undefined}
            className={`rounded-xl border px-3 py-2.5 ${step === i + 1 ? 'border-veil-500 bg-veil-500/10 text-mist-100' : step > i + 1 ? 'border-ok-400/30 text-ok-400' : 'border-ink-700 text-mist-400'}`}>
            <span className="font-semibold">{i + 1}.</span> {s}
          </li>
        ))}
      </ol>

      {err && <div className="mt-6"><ErrorState message={err} /></div>}

      {step === 1 && (
        <Card className="mt-8 p-6 sm:p-8">
          <fieldset>
            <legend className="label">Amount (TAZ — testnet ZEC, no monetary value)</legend>
            <div className="flex flex-wrap gap-2">
              {PRESETS.map((p) => (
                <button key={p} type="button" onClick={() => setAmount(p)}
                  className={`rounded-xl border px-4 py-2 text-sm font-semibold ${amount === p ? 'border-veil-500 bg-veil-500/15 text-mist-100' : 'border-ink-600 text-mist-300 hover:border-ink-600 hover:text-mist-100'}`}>
                  {p}
                </button>
              ))}
              <label className="min-w-40 flex-1">
                <span className="sr-only">Custom amount</span>
                <input className="input" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} aria-invalid={!zat} />
              </label>
            </div>
            {!zat && <p className="mt-2 text-sm text-risk-400">Enter a positive amount with up to 8 decimal places.</p>}
          </fieldset>

          <fieldset className="mt-8">
            <legend className="label">Payment method</legend>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className={`card cursor-pointer p-4 ${mode === 'testnet_manual' ? 'border-glow-400/70' : ''} ${!config.data?.testnet_enabled ? 'cursor-not-allowed opacity-60' : ''}`}>
                <input type="radio" name="mode" className="sr-only" checked={mode === 'testnet_manual'} disabled={!config.data?.testnet_enabled} onChange={() => setMode('testnet_manual')} />
                <p className="flex items-center gap-2 font-semibold text-mist-100"><Radio className="size-4 text-glow-300" /> Zcash testnet (shielded)</p>
                <p className="mt-1 text-sm text-mist-300">Real ZIP-321 request. Pay from any testnet wallet that supports payment URIs.</p>
                {!config.data?.testnet_enabled && <p className="mt-2 text-xs text-warn-400">Unavailable: {config.data?.testnet_blocker}</p>}
              </label>
              <label className={`card cursor-pointer border-dashed p-4 ${mode === 'simulated' ? 'border-veil-400/70' : ''} ${!config.data?.simulation_enabled ? 'cursor-not-allowed opacity-60' : ''}`}>
                <input type="radio" name="mode" className="sr-only" checked={mode === 'simulated'} disabled={!config.data?.simulation_enabled} onChange={() => setMode('simulated')} />
                <p className="flex items-center gap-2 font-semibold text-mist-100"><FlaskConical className="size-4 text-veil-300" /> Simulation</p>
                <p className="mt-1 text-sm text-mist-300">No blockchain transaction. For walking through the flow.</p>
              </label>
            </div>
          </fieldset>

          <div className="mt-8 rounded-xl border border-ink-700 bg-ink-850 p-4 text-sm text-mist-300">
            <p className="flex items-center gap-2 font-semibold text-mist-100"><Lock className="size-4 text-veil-300" /> What VEILCARE stores</p>
            <p className="mt-1">Campaign, amount, a random reference and a hash of your receipt code. No name, email, IP log, wallet address or keys.</p>
          </div>

          <Button className="mt-6 w-full sm:w-auto" onClick={start} disabled={!zat} loading={busy}>
            Create {mode === 'simulated' ? 'simulated donation' : 'payment request'}
          </Button>
        </Card>
      )}

      {created && intent && (
        <div className="mt-8 grid gap-6 lg:grid-cols-[1fr_340px]">
          <Card className="p-6 sm:p-8">
            {intent.simulated ? (
              <>
                <Notice tone="demo" title="Simulated donation — no funds will move">
                  This walks through the flow without a blockchain transaction. It will be counted separately as "simulated".
                </Notice>
                <p className="mt-6 text-sm text-mist-300">Amount</p>
                <p className="font-display text-4xl text-mist-100">{prefs.hideAmounts ? '•••' : formatZec(intent.amount_zat)} <span className="text-xl text-mist-400">TAZ</span></p>
                {intent.status === 'awaiting_payment' && (
                  <Button className="mt-6" onClick={simulate} loading={busy}><FlaskConical className="size-4" /> Simulate confirmation</Button>
                )}
              </>
            ) : (
              <>
                <h2 className="font-display text-2xl">Scan with your Zcash testnet wallet</h2>
                <div className="mt-6 flex flex-col items-center gap-6 sm:flex-row sm:items-start">
                  {intent.payment_uri && <QRCode value={intent.payment_uri} label="ZIP-321 payment request QR code" />}
                  <div className="min-w-0 flex-1 space-y-4 text-sm">
                    <div><p className="text-mist-400">Amount</p><p className="font-display text-3xl text-mist-100">{formatZec(intent.amount_zat)} TAZ</p></div>
                    <div><p className="text-mist-400">Recipient (VEILCARE operator testnet address)</p><p className="break-all font-mono text-xs text-mist-200">{intent.recipient_address}</p></div>
                    <div><p className="text-mist-400">Encrypted memo reference</p><p className="font-mono text-mist-100">{intent.reference}</p></div>
                    <div className="flex flex-wrap gap-2">
                      {intent.payment_uri && <a href={intent.payment_uri} className="inline-flex items-center gap-2 rounded-xl bg-veil-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-veil-400">Open in wallet</a>}
                      {intent.payment_uri && <CopyButton text={intent.payment_uri} label="Copy URI" />}
                    </div>
                  </div>
                </div>
                <Notice tone="info" title="How confirmation works in this build">
                  The VEILCARE operator checks the receiving wallet (which can decrypt incoming shielded notes) and records the
                  transaction ID. This page refreshes automatically. Automated viewing-key scanning is on the roadmap.
                </Notice>
              </>
            )}

            <div className="mt-6 flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-ink-700 pt-5 text-sm">
              <span className="flex items-center gap-2">
                {intent.status === 'confirmed' ? <CheckCircle2 className="size-4 text-ok-400" /> : <Timer className="size-4 text-warn-400" />}
                <span className="font-semibold capitalize text-mist-100">{intent.status.replace('_', ' ')}</span>
              </span>
              {intent.status === 'awaiting_payment' && <span className="text-mist-400">Expires {formatDateTime(intent.expires_at)}</span>}
              {intent.txid && <span className="font-mono text-xs text-mist-300">txid {shorten(intent.txid)}</span>}
            </div>
          </Card>

          <Card className="h-fit p-6">
            <p className="flex items-center gap-2 font-semibold text-mist-100"><KeyRound className="size-4 text-veil-300" /> Your private receipt code</p>
            <p className="mt-2 text-sm text-mist-300">Shown once. Anyone holding it can check this donation's status — so keep it private. VEILCARE only stores its hash.</p>
            <p className="mt-4 break-all rounded-xl border border-ink-600 bg-ink-850 p-3 font-mono text-xs text-mist-100">{created.receipt_token}</p>
            <div className="mt-4 flex flex-wrap gap-2">
              <CopyButton text={created.receipt_token} />
              {prefs.saveReceiptsLocally && !receiptSaved && (
                <Button variant="secondary" onClick={() => {
                  addReceipt({ token: created.receipt_token, campaign_title: c.title, amount_zat: created.amount_zat, simulated: created.simulated, saved_at: new Date().toISOString() })
                  setReceiptSaved(true)
                }}>Save in this browser</Button>
              )}
              {receiptSaved && <span className="self-center text-sm text-ok-400">Saved locally</span>}
            </div>
            <Link to="/transparency#receipt" className="mt-4 inline-block text-sm text-glow-300">Verify a receipt →</Link>
          </Card>
        </div>
      )}
    </div>
  )
}
