import { Link2, ShieldCheck, ShieldX } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { StatusBadge, campaignStatuses } from '../components/StatusBadge'
import { Button, Card, ErrorState, ExternalLink, Loading, Notice, PageHeader, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { formatDate, formatDateTime, formatZec, shorten } from '../lib/format'
import type { ReceiptCheck } from '../lib/types'

function ReceiptVerifier() {
  const [token, setToken] = useState('')
  const [res, setRes] = useState<ReceiptCheck | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  return (
    <Card className="scroll-mt-24 p-6" >
      <div id="receipt" className="scroll-mt-28" />
      <h2 className="font-display text-2xl">Verify a private receipt</h2>
      <p className="mt-2 text-sm text-mist-300">Paste the receipt code you received when donating. It is hashed and compared on the server; nothing else about you is needed or stored.</p>
      <form className="mt-4 flex flex-col gap-3 sm:flex-row" onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setErr(null); setRes(null)
        try { setRes(await api.verifyReceipt(token.trim())) } catch (x) { setErr((x as Error).message) } finally { setBusy(false) }
      }}>
        <label className="flex-1"><span className="sr-only">Receipt code</span>
          <input className="input font-mono" value={token} onChange={(e) => setToken(e.target.value)} placeholder="Receipt code" autoComplete="off" spellCheck={false} minLength={16} />
        </label>
        <Button type="submit" loading={busy} disabled={token.trim().length < 16}>Verify</Button>
      </form>
      <div className="mt-4" aria-live="polite">
        {err && <Notice tone="warn" title="Could not verify">{err}</Notice>}
        {res && (res.valid ? (
          <Notice tone={res.simulated ? 'demo' : 'info'} title={`Receipt valid — ${res.status?.replace('_', ' ')}${res.simulated ? ' (SIMULATED)' : ''}`}>
            {res.campaign_title} · {formatZec(res.amount_zat ?? 0)} TAZ on {res.network}
            {res.confirmed_at && <> · confirmed {formatDateTime(res.confirmed_at)}</>}
            {res.txid && <> · txid <span className="font-mono">{shorten(res.txid)}</span></>}
          </Notice>
        ) : <Notice tone="warn" title="No donation matches this receipt code" />)}
      </div>
    </Card>
  )
}

export default function Transparency() {
  const { hash } = useLocation()
  const events = useAsync(() => api.auditEvents(100), [])
  const chain = useAsync(() => api.auditVerify(), [])
  const campaigns = useAsync(() => api.campaigns(), [])

  useEffect(() => {
    if (hash === '#receipt') setTimeout(() => document.getElementById('receipt')?.scrollIntoView({ behavior: 'smooth' }), 50)
  }, [hash])

  return (
    <div>
      <PageHeader eyebrow="Transparency reports" title="Accountability without surveillance">
        Every action VEILCARE takes is appended to a public, hash-chained audit log. Each entry commits to the one before it,
        so silent edits break the chain. Entries record what happened — never who donated or who was helped.
      </PageHeader>

      <div className="grid gap-6 lg:grid-cols-[1fr_1.2fr]">
        <ReceiptVerifier />
        <Card className="p-6">
          <h2 className="font-display text-2xl">Audit chain integrity</h2>
          {chain.loading ? <Loading label="Verifying chain" /> : chain.error ? <ErrorState message={chain.error} onRetry={chain.reload} /> : (
            <div className="mt-4 flex items-center gap-4">
              {chain.data!.valid ? <ShieldCheck className="size-10 text-ok-400" /> : <ShieldX className="size-10 text-risk-400" />}
              <div>
                <p className="font-semibold text-mist-100">{chain.data!.valid ? 'Chain intact' : `Chain broken at event #${chain.data!.first_broken_id}`}</p>
                <p className="text-sm text-mist-400">{chain.data!.events_checked} events re-hashed with SHA-256 just now</p>
              </div>
              <Button variant="secondary" className="ml-auto" onClick={() => { chain.reload(); events.reload() }}>Re-verify</Button>
            </div>
          )}
          <p className="mt-4 text-xs text-mist-400">Limitation: the log is hosted by VEILCARE. Publishing periodic chain heads to an external timestamp (for example a Zcash memo) is on the roadmap.</p>
        </Card>
      </div>

      <section className="mt-10">
        <h2 className="font-display text-2xl">Audit log</h2>
        {events.loading && !events.data ? <Loading /> : events.error ? <ErrorState message={events.error} onRetry={events.reload} /> : (
          <div className="mt-4 max-h-[480px] overflow-auto rounded-2xl border border-ink-700">
            <table className="w-full min-w-[820px] text-left text-sm">
              <caption className="sr-only">Audit events, newest first</caption>
              <thead className="sticky top-0 bg-ink-850 text-xs uppercase tracking-wider text-mist-400">
                <tr><th className="px-4 py-3">#</th><th className="px-4 py-3">Time</th><th className="px-4 py-3">Actor</th><th className="px-4 py-3">Action</th><th className="px-4 py-3">Detail</th><th className="px-4 py-3">Hash</th></tr>
              </thead>
              <tbody className="divide-y divide-ink-700 bg-ink-900/60">
                {events.data!.map((e) => (
                  <tr key={e.id}>
                    <td className="px-4 py-2.5 text-mist-400">{e.id}</td>
                    <td className="whitespace-nowrap px-4 py-2.5 text-mist-300">{formatDateTime(e.at)}</td>
                    <td className="px-4 py-2.5 text-mist-300">{e.actor}</td>
                    <td className="px-4 py-2.5 font-mono text-xs text-mist-100">{e.action}</td>
                    <td className="max-w-xs truncate px-4 py-2.5 text-mist-400" title={e.detail}>{e.detail || '—'}</td>
                    <td className="px-4 py-2.5 font-mono text-xs text-veil-300" title={`prev ${e.prev_hash}`}><Link2 className="mr-1 inline size-3" />{e.hash.slice(0, 12)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="mt-10">
        <h2 className="font-display text-2xl">Source register</h2>
        <p className="mt-1 text-sm text-mist-400">Every listing and the exact page it is based on.</p>
        {campaigns.loading && !campaigns.data ? <Loading /> : campaigns.error ? <ErrorState message={campaigns.error} onRetry={campaigns.reload} /> : (
          <ul className="mt-4 divide-y divide-ink-700 rounded-2xl border border-ink-700 bg-ink-900/60">
            {campaigns.data!.map((c) => (
              <li key={c.id} className="flex flex-col gap-2 px-5 py-4 md:flex-row md:items-center md:justify-between">
                <div className="min-w-0">
                  <p className="font-semibold text-mist-100">{c.title}</p>
                  <p className="truncate text-sm">{c.source_url ? <ExternalLink href={c.source_url}>{c.source_url}</ExternalLink> : <span className="text-mist-400">No source — fictional demonstration</span>}</p>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  {campaignStatuses(c).slice(0, 2).map((s) => <StatusBadge key={s} status={s} />)}
                  <span className="text-xs text-mist-400">{c.source_checked_at ? `checked ${formatDate(c.source_checked_at)}` : ''}</span>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
