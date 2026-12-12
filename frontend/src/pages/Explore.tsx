import { Search, SearchX } from 'lucide-react'
import { useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { CampaignCard } from '../components/CampaignCard'
import { STATUS_LEGEND, StatusBadge } from '../components/StatusBadge'
import { EmptyState, ErrorState, Loading, PageHeader, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { CATEGORY_LABEL } from '../lib/format'

const COUNTRIES = [
  { code: '', label: 'All regions' },
  { code: 'GLOBAL', label: 'Global programs' },
  { code: 'KZ', label: 'Kazakhstan' },
  { code: 'UA', label: 'Ukraine' },
  { code: 'SD', label: 'Sudan' },
  { code: 'DEMO', label: 'Fictional (demo)' },
]

export default function Explore() {
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const category = params.get('category') ?? ''
  const country = params.get('country') ?? ''
  const type = params.get('type') ?? ''

  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  const { data, error, loading, reload } = useAsync(
    () => api.campaigns({ category, country, listing_type: type }),
    [category, country, type],
  )
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    if (!needle) return data ?? []
    return (data ?? []).filter((c) =>
      [c.title, c.summary, c.region, c.organization?.name ?? ''].some((s) => s.toLowerCase().includes(needle)))
  }, [data, q])

  return (
    <div>
      <PageHeader eyebrow="Global campaign explorer" title="Find humanitarian work you can verify">
        Real organizations appear as <strong className="text-mist-100">informational listings</strong> linked to their
        official sources. Only clearly marked <strong className="text-mist-100">demonstration</strong> campaigns accept
        testnet donations through VEILCARE.
      </PageHeader>

      <div className="card mb-8 grid gap-3 p-4 md:grid-cols-[1.6fr_1fr_1fr_1fr]">
        <label className="relative">
          <span className="sr-only">Search</span>
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-mist-400" aria-hidden />
          <input className="input pl-9" placeholder="Search organizations, programs, regions" value={q} onChange={(e) => set('q', e.target.value)} />
        </label>
        <label>
          <span className="sr-only">Category</span>
          <select className="input" value={category} onChange={(e) => set('category', e.target.value)}>
            <option value="">All categories</option>
            {Object.entries(CATEGORY_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label>
          <span className="sr-only">Region</span>
          <select className="input" value={country} onChange={(e) => set('country', e.target.value)}>
            {COUNTRIES.map((c) => <option key={c.code} value={c.code}>{c.label}</option>)}
          </select>
        </label>
        <label>
          <span className="sr-only">Listing type</span>
          <select className="input" value={type} onChange={(e) => set('type', e.target.value)}>
            <option value="">All listing types</option>
            <option value="informational">Informational listings</option>
            <option value="demonstration">Demonstration campaigns</option>
            <option value="partner_authorized">Partner authorized</option>
          </select>
        </label>
      </div>

      <details className="mb-8 text-sm text-mist-300">
        <summary className="cursor-pointer font-semibold text-mist-200">What do the statuses mean?</summary>
        <ul className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {STATUS_LEGEND.map((s) => (
            <li key={s.key} className="flex flex-col gap-1.5"><span><StatusBadge status={s.key} /></span><span className="text-mist-400">{s.help}</span></li>
          ))}
        </ul>
      </details>

      {loading && !data ? <Loading label="Loading listings" /> : error ? <ErrorState message={error} onRetry={reload} /> : filtered.length === 0 ? (
        <EmptyState title="No listings match these filters" icon={<SearchX className="size-6" />}>
          {type === 'partner_authorized'
            ? 'VEILCARE has no authorized partners yet. Organizations appear here only after written authorization.'
            : 'Try a broader category or region, or clear your search.'}
        </EmptyState>
      ) : (
        <>
          <p className="mb-4 text-sm text-mist-400" aria-live="polite">{filtered.length} listing{filtered.length === 1 ? '' : 's'}</p>
          <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {filtered.map((c) => <CampaignCard key={c.id} c={c} />)}
          </div>
        </>
      )}
    </div>
  )
}
