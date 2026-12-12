import { Link } from 'react-router-dom'
import { ProgressBlock } from '../components/Progress'
import { Card, ErrorState, Loading, Notice, PageHeader, Stat, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { CATEGORY_LABEL } from '../lib/format'
import type { Category } from '../lib/types'

function BarList({ data, labels }: { data: Record<string, number>; labels: Record<string, string> }) {
  const entries = Object.entries(data).sort((a, b) => b[1] - a[1])
  const max = Math.max(1, ...entries.map(([, v]) => v))
  return (
    <ul className="space-y-3">
      {entries.map(([k, v]) => (
        <li key={k} className="grid grid-cols-[130px_1fr_32px] items-center gap-3 text-sm">
          <span className="truncate text-mist-300">{labels[k] ?? k}</span>
          <span className="h-2.5 rounded-full bg-ink-800">
            <span className="block h-full rounded-full bg-gradient-to-r from-veil-500 to-glow-400" style={{ width: `${(v / max) * 100}%` }} />
          </span>
          <span className="text-right font-semibold text-mist-100">{v}</span>
        </li>
      ))}
    </ul>
  )
}

const LISTING_LABEL: Record<string, string> = { informational: 'Informational', demonstration: 'Demonstration', partner_authorized: 'Partner authorized' }

export default function Impact() {
  const { data, error, loading, reload } = useAsync(() => api.impact(), [])
  if (loading && !data) return <Loading label="Loading impact data" />
  if (error || !data) return <ErrorState message={error ?? 'No data'} onRetry={reload} />
  const intents = data.donation_intents_by_status
  return (
    <div>
      <PageHeader eyebrow="Impact dashboard" title="Only numbers we can stand behind">
        Every figure below is computed live from VEILCARE's own records. We do not estimate or display impact figures for
        real organizations — follow their official reports instead.
      </PageHeader>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Organizations listed" value={data.organizations} hint={`${data.veilcare_authorized_partners} authorized partners`} />
        <Stat label="Sources verified" value={data.sources_verified} hint={`${data.sources_pending} pending manual check`} />
        <Stat label="Donations confirmed" value={intents.confirmed ?? 0} hint="testnet + simulated, all demo" />
        <Stat label="Credentials issued" value={data.credentials_issued} hint="demo issuer, claims not stored" />
      </div>

      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        <Card className="p-6"><h2 className="mb-5 font-display text-xl">Listings by cause</h2><BarList data={data.listings_by_category} labels={CATEGORY_LABEL as Record<Category, string>} /></Card>
        <Card className="p-6"><h2 className="mb-5 font-display text-xl">Listings by type</h2><BarList data={data.listings_by_type} labels={LISTING_LABEL} /></Card>
      </div>

      <section className="mt-10">
        <h2 className="font-display text-2xl">Demonstration campaign progress</h2>
        <p className="mt-1 text-sm text-mist-400">Fictional campaigns · Zcash testnet (TAZ) · aggregate only, no donor-level data exists to show.</p>
        <div className="mt-6 grid gap-5 lg:grid-cols-3">
          {data.demo_campaign_progress.map((p) => (
            <Card key={p.campaign_id} className="p-6">
              <Link to={`/campaigns/${p.campaign_id}`} className="font-display text-lg hover:text-veil-300">{p.title}</Link>
              <div className="mt-5"><ProgressBlock p={p} /></div>
            </Card>
          ))}
        </div>
      </section>

      <div className="mt-10"><Notice tone="info" title="Why are real organizations' totals missing?">{data.note}</Notice></div>
    </div>
  )
}
