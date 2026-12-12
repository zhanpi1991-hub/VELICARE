import { BadgeCheck, EyeOff, Fingerprint, KeyRound, ShieldX, Trash2, XCircle } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Button, Card, Notice, PageHeader } from '../components/ui'
import { api } from '../lib/api'
import { formatDate } from '../lib/format'
import type { PresentationResult } from '../lib/types'
import {
  clearCredential, createPresentation, deleteHolderKey, getHolderKey, getOrCreateHolderKey, loadCredential,
  parseIssuance, publicJwk, saveCredential, type StoredCredential,
} from '../lib/veilid'

const CLAIM_LABEL: Record<string, string> = {
  age_over_18: 'Age over 18',
  region: 'Region',
  eligible_program: 'Eligible program',
  household_size_band: 'Household size',
  displacement_status: 'Displacement status',
}

function show(v: unknown) {
  return typeof v === 'boolean' ? (v ? 'Yes' : 'No') : String(v)
}

export default function VeilId() {
  const [hasKey, setHasKey] = useState<boolean | null>(null)
  const [cred, setCred] = useState<StoredCredential | null>(loadCredential)
  const [form, setForm] = useState({ age_over_18: true, region: 'Fictional Steppe Region', eligible_program: 'clean-water-access', household_size_band: '3-5', displacement_status: 'none' })
  const [disclose, setDisclose] = useState<string[]>(['age_over_18', 'eligible_program'])
  const [result, setResult] = useState<PresentationResult | null>(null)
  const [lastPresentation, setLastPresentation] = useState<string>('')
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!window.isSecureContext || !crypto?.subtle) { setErr('VEIL ID needs a secure context (https or localhost) for WebCrypto.'); return }
    getHolderKey().then((k) => setHasKey(!!k)).catch(() => setHasKey(false))
  }, [])

  const parsed = cred ? parseIssuance(cred.sd_jwt) : null

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label); setErr(null)
    try { await fn() } catch (e) { setErr((e as Error).message) } finally { setBusy(null) }
  }

  const createKey = () => run('key', async () => { await getOrCreateHolderKey(); setHasKey(true) })

  const issue = () => run('issue', async () => {
    const pair = await getOrCreateHolderKey()
    setHasKey(true)
    const r = await api.issueCredential(await publicJwk(pair), form)
    const stored = { sd_jwt: r.sd_jwt, jti: r.jti, issued_at: r.issued_at, expires_at: r.expires_at }
    saveCredential(stored); setCred(stored); setResult(null)
  })

  const present = () => run('present', async () => {
    if (!cred) return
    const pair = await getHolderKey()
    if (!pair) throw new Error('Holder key missing from this browser. Issue a new credential.')
    const ch = await api.challenge()
    const p = await createPresentation(cred.sd_jwt, disclose, ch.nonce, ch.audience, pair.privateKey)
    setLastPresentation(p)
    setResult(await api.verifyPresentation(p, ch.nonce))
  })

  const revoke = () => run('revoke', async () => {
    if (!cred) return
    await api.revokeCredential(cred.jti)
    setResult(null)
  })

  const wipe = () => run('wipe', async () => {
    clearCredential(); await deleteHolderKey(); setCred(null); setHasKey(false); setResult(null); setLastPresentation('')
  })

  return (
    <div>
      <PageHeader eyebrow="VEIL ID · Selective-disclosure credentials" title="Prove what matters. Reveal nothing else.">
        A beneficiary receives a signed credential from a (demo) issuer and later shows a verifier only the claims a
        program requires. Built on <strong className="text-mist-100">SD-JWT (IETF RFC 9901)</strong> with ES256 signatures
        and holder key binding.
      </PageHeader>

      <div className="mb-8">
        <Notice tone="warn" title="This is selective disclosure — not a zero-knowledge proof">
          The verifier sees the exact values of the claims you reveal (for example "Age over 18: Yes"), checked against the
          issuer's signature. Hidden claims stay as salted hashes. Zero-knowledge predicates are on the roadmap. The issuer is
          a VEILCARE demo key, not an official authority.
        </Notice>
      </div>

      {err && <div className="mb-6"><Notice tone="warn" title="Action failed">{err}</Notice></div>}

      <div className="grid gap-6 lg:grid-cols-3">
        {/* 1 — holder key */}
        <Card className="p-6">
          <p className="eyebrow">Step 1 · Holder</p>
          <h2 className="mt-2 flex items-center gap-2 font-display text-xl"><KeyRound className="size-5 text-veil-300" /> Device key</h2>
          <p className="mt-2 text-sm text-mist-300">A P-256 key generated in this browser with WebCrypto, stored as non-extractable. The private key cannot be exported — not even by VEILCARE's own code.</p>
          <p className="mt-4 text-sm">{hasKey === null ? 'Checking…' : hasKey ? <span className="text-ok-400">Key present on this device</span> : <span className="text-mist-400">No key yet</span>}</p>
          {!hasKey && <Button className="mt-4" variant="secondary" onClick={createKey} loading={busy === 'key'} disabled={hasKey === null}>Generate device key</Button>}
        </Card>

        {/* 2 — issuance */}
        <Card className="p-6">
          <p className="eyebrow">Step 2 · Demo issuer</p>
          <h2 className="mt-2 flex items-center gap-2 font-display text-xl"><Fingerprint className="size-5 text-veil-300" /> Issue credential</h2>
          <p className="mt-2 text-sm text-mist-300">Coarse attributes only. VEILCARE never asks for names, IDs, documents or medical data — and stores no claim values.</p>
          <form className="mt-4 space-y-3" onSubmit={(e) => { e.preventDefault(); void issue() }}>
            <label className="flex items-center gap-2 text-sm text-mist-200">
              <input type="checkbox" checked={form.age_over_18} onChange={(e) => setForm({ ...form, age_over_18: e.target.checked })} className="size-4 accent-veil-500" /> Age over 18
            </label>
            <label className="block"><span className="label">Region (coarse)</span><input className="input" value={form.region} maxLength={80} onChange={(e) => setForm({ ...form, region: e.target.value })} required /></label>
            <label className="block"><span className="label">Eligible program</span>
              <select className="input" value={form.eligible_program} onChange={(e) => setForm({ ...form, eligible_program: e.target.value })}>
                <option value="clean-water-access">Clean water access</option>
                <option value="mobile-clinic">Mobile clinic</option>
                <option value="flood-preparedness">Flood preparedness</option>
              </select>
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="block"><span className="label">Household</span>
                <select className="input" value={form.household_size_band} onChange={(e) => setForm({ ...form, household_size_band: e.target.value })}>
                  {['1-2', '3-5', '6+'].map((b) => <option key={b}>{b}</option>)}
                </select>
              </label>
              <label className="block"><span className="label">Displacement</span>
                <select className="input" value={form.displacement_status} onChange={(e) => setForm({ ...form, displacement_status: e.target.value })}>
                  <option value="none">None</option><option value="internally_displaced">Internally displaced</option><option value="refugee">Refugee</option>
                </select>
              </label>
            </div>
            <Button type="submit" className="w-full" loading={busy === 'issue'}>{cred ? 'Re-issue credential' : 'Issue credential'}</Button>
          </form>
        </Card>

        {/* 3 — presentation */}
        <Card className="p-6">
          <p className="eyebrow">Step 3 · Verifier</p>
          <h2 className="mt-2 flex items-center gap-2 font-display text-xl"><EyeOff className="size-5 text-veil-300" /> Present selectively</h2>
          {!parsed ? (
            <p className="mt-4 text-sm text-mist-400">Issue a credential first.</p>
          ) : (
            <>
              <p className="mt-2 text-sm text-mist-300">Choose what this verifier may see. A fresh one-time nonce prevents replay.</p>
              <fieldset className="mt-4 space-y-2">
                <legend className="sr-only">Claims to disclose</legend>
                {parsed.disclosures.map((d) => (
                  <label key={d.name} className="flex items-center justify-between gap-3 rounded-lg border border-ink-700 px-3 py-2 text-sm">
                    <span className="flex items-center gap-2">
                      <input type="checkbox" className="size-4 accent-veil-500" checked={disclose.includes(d.name)}
                        onChange={(e) => setDisclose(e.target.checked ? [...disclose, d.name] : disclose.filter((n) => n !== d.name))} />
                      {CLAIM_LABEL[d.name] ?? d.name}
                    </span>
                    <span className="text-mist-400">{show(d.value)}</span>
                  </label>
                ))}
              </fieldset>
              <Button className="mt-4 w-full" onClick={present} loading={busy === 'present'}>Create & verify presentation</Button>
            </>
          )}
        </Card>
      </div>

      {result && (
        <Card className={`mt-8 p-6 sm:p-8 ${result.verified ? 'border-ok-400/40' : 'border-risk-400/40'}`}>
          <div className="flex flex-wrap items-center gap-3">
            {result.verified ? <BadgeCheck className="size-7 text-ok-400" /> : <XCircle className="size-7 text-risk-400" />}
            <h2 className="font-display text-2xl">{result.verified ? 'Verified by the server' : 'Verification failed'}</h2>
          </div>
          {result.error && <p className="mt-2 text-sm text-risk-400">{result.error}</p>}
          <div className="mt-6 grid gap-6 md:grid-cols-2">
            <div>
              <p className="text-sm font-semibold text-mist-100">The verifier learned</p>
              {Object.keys(result.disclosed_claims).length === 0 ? <p className="mt-2 text-sm text-mist-400">Nothing.</p> : (
                <ul className="mt-2 space-y-1.5 text-sm">
                  {Object.entries(result.disclosed_claims).map(([k, v]) => (
                    <li key={k} className="flex justify-between rounded-lg bg-ink-850 px-3 py-2"><span className="text-mist-300">{CLAIM_LABEL[k] ?? k}</span><span className="text-mist-100">{show(v)}</span></li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <p className="text-sm font-semibold text-mist-100">Stayed hidden</p>
              <ul className="mt-2 space-y-1.5 text-sm">
                {parsed?.disclosures.filter((d) => !(d.name in result.disclosed_claims)).map((d) => (
                  <li key={d.name} className="flex justify-between rounded-lg border border-dashed border-ink-600 px-3 py-2"><span className="text-mist-300">{CLAIM_LABEL[d.name] ?? d.name}</span><span className="text-mist-400">salted hash only</span></li>
                ))}
              </ul>
            </div>
          </div>
          <p className="mt-6 text-xs text-mist-400">{result.method}</p>
          {lastPresentation && (
            <details className="mt-4 text-xs">
              <summary className="cursor-pointer text-mist-300">Raw presentation sent to the verifier</summary>
              <p className="mt-2 break-all rounded-lg bg-ink-850 p-3 font-mono text-mist-300">{lastPresentation}</p>
            </details>
          )}
        </Card>
      )}

      {cred && (
        <Card className="mt-8 flex flex-col gap-4 p-6 sm:flex-row sm:items-center sm:justify-between">
          <div className="text-sm">
            <p className="font-semibold text-mist-100">Credential in this browser</p>
            <p className="text-mist-400">Issued {formatDate(cred.issued_at)} · expires {formatDate(cred.expires_at)} · id <span className="font-mono">{cred.jti.slice(0, 10)}…</span></p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={revoke} loading={busy === 'revoke'}><ShieldX className="size-4" /> Revoke</Button>
            <Button variant="danger" onClick={wipe} loading={busy === 'wipe'}><Trash2 className="size-4" /> Delete from device</Button>
          </div>
        </Card>
      )}
    </div>
  )
}
