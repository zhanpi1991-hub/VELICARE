import { Ban, CheckCircle2, QrCode, ShieldAlert, Smartphone, Puzzle } from 'lucide-react'
import { useState } from 'react'
import { Button, Card, ExternalLink, Notice, PageHeader } from '../components/ui'
import { api } from '../lib/api'
import type { AddressCheck } from '../lib/types'

export default function Wallet() {
  const [address, setAddress] = useState('')
  const [result, setResult] = useState<AddressCheck | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  async function check() {
    setBusy(true); setErr(null); setResult(null)
    try { setResult(await api.checkAddress(address)) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }

  return (
    <div>
      <PageHeader eyebrow="Wallet connection" title="Your wallet stays yours">
        Zcash has no browser-injection standard like Ethereum's. VEILCARE therefore "connects" the safest way available:
        it hands your wallet a standard <strong className="text-mist-100">ZIP-321 payment request</strong> (link or QR) and
        your wallet does everything else.
      </PageHeader>

      <Card className="mb-10 border-risk-400/40 p-6">
        <div className="flex gap-4">
          <ShieldAlert className="size-7 shrink-0 text-risk-400" aria-hidden />
          <div>
            <p className="font-display text-xl text-mist-100">VEILCARE will never ask for your seed phrase or private keys.</p>
            <p className="mt-1 text-sm text-mist-300">No page, form, support agent or "verification" step here needs them. Anyone who asks is trying to steal your funds.</p>
          </div>
        </div>
      </Card>

      <div className="grid gap-5 md:grid-cols-3">
        <Card className="p-6">
          <QrCode className="size-6 text-glow-300" />
          <h2 className="mt-4 font-display text-xl">ZIP-321 request</h2>
          <p className="mt-2 text-sm text-mist-300">Each donation produces a <code className="text-mist-100">zcash:</code> URI with amount and an encrypted memo reference. Scan it or open it in a compatible wallet.</p>
          <p className="mt-4 flex items-center gap-2 text-sm text-ok-400"><CheckCircle2 className="size-4" /> Implemented</p>
        </Card>
        <Card className="p-6">
          <Smartphone className="size-6 text-glow-300" />
          <h2 className="mt-4 font-display text-xl">Testnet-capable wallets</h2>
          <p className="mt-2 text-sm text-mist-300">Use a wallet build that supports Zcash testnet and shielded (Orchard/Sapling) addresses, e.g. developer tools such as <code className="text-mist-100">zcash-devtool</code> or Zingo's CLI. Get free TAZ from a testnet faucet.</p>
          <p className="mt-4 text-sm text-mist-400">Check your wallet's docs for testnet support before use.</p>
        </Card>
        <Card className="p-6">
          <Puzzle className="size-6 text-veil-300" />
          <h2 className="mt-4 font-display text-xl">Browser wallet (roadmap)</h2>
          <p className="mt-2 text-sm text-mist-300">ChainSafe's WebZjs and its MetaMask Snap bring shielded ZEC to the browser. Integrating it is planned; it is <strong className="text-mist-100">not</strong> wired into this build.</p>
          <p className="mt-4 flex items-center gap-2 text-sm text-mist-400"><Ban className="size-4" /> Not integrated</p>
        </Card>
      </div>

      <Card className="mt-10 p-6 sm:p-8">
        <h2 className="font-display text-2xl">Check a Zcash address</h2>
        <p className="mt-2 max-w-2xl text-sm text-mist-300">
          Validates the Bech32/Bech32m checksum and network prefix of a Unified or Sapling address (format only — it cannot
          prove who controls it). Transparent addresses are rejected because VEILCARE only requests shielded payments.
        </p>
        <form className="mt-5 flex flex-col gap-3 sm:flex-row" onSubmit={(e) => { e.preventDefault(); void check() }}>
          <label className="flex-1">
            <span className="sr-only">Zcash address</span>
            <input className="input font-mono" placeholder="utest1… or ztestsapling1…" value={address} onChange={(e) => setAddress(e.target.value)} autoComplete="off" spellCheck={false} />
          </label>
          <Button type="submit" loading={busy} disabled={!address.trim()}>Check address</Button>
        </form>
        <div className="mt-4" aria-live="polite">
          {err && <Notice tone="warn" title="Could not check">{err}</Notice>}
          {result && (result.valid
            ? <Notice tone="info" title={`Valid ${result.kind} address on ${result.network}`}>{result.network === 'mainnet' ? 'This is a MAINNET address. VEILCARE only uses testnet in this build.' : 'Ready for testnet use.'}</Notice>
            : <Notice tone="warn" title="Not a valid shielded address">{result.reason}</Notice>)}
        </div>
      </Card>

      <p className="mt-8 text-sm text-mist-400">
        Specification: <ExternalLink href="https://zips.z.cash/zip-0321">ZIP-321 Payment Request URIs</ExternalLink> ·{' '}
        <ExternalLink href="https://zips.z.cash/zip-0316">ZIP-316 Unified Addresses</ExternalLink>
      </p>
    </div>
  )
}
