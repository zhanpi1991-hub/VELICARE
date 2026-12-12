import { CheckCircle2, Circle, ExternalLink as ExtIcon } from 'lucide-react'
import { StatusBadge } from '../components/StatusBadge'
import { ErrorState, ExternalLink, Loading, PageHeader, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { formatDate } from '../lib/format'

const LADDER = [
  { title: 'Official source verified', text: 'The exact official page was fetched and its title matched the organization. Date recorded.', reached: true },
  { title: 'Organization verified', text: 'Registration and official contact confirmed by a documented manual review.', reached: false },
  { title: 'Partner authorized', text: 'Written authorization from the organization plus a verified receiving mechanism they control.', reached: false },
]

export default function Organizations() {
  const { data, error, loading, reload } = useAsync(() => api.organizations(), [])
  return (
    <div>
      <PageHeader eyebrow="Organization verification" title="Trust is earned in steps — and shown honestly">
        A real organization is not automatically a VEILCARE partner. Each level below requires more evidence. No organization
        has reached "Partner authorized", so VEILCARE routes no donations to any of them.
      </PageHeader>

      <ol className="mb-12 grid gap-4 md:grid-cols-3">
        {LADDER.map((l, i) => (
          <li key={l.title} className="card p-5">
            <p className="flex items-center gap-2 text-sm font-semibold text-mist-100">
              {l.reached ? <CheckCircle2 className="size-4 text-ok-400" /> : <Circle className="size-4 text-mist-400" />} Level {i + 1}: {l.title}
            </p>
            <p className="mt-2 text-sm text-mist-300">{l.text}</p>
          </li>
        ))}
      </ol>

      {loading && !data ? <Loading /> : error ? <ErrorState message={error} onRetry={reload} /> : (
        <div className="overflow-x-auto rounded-2xl border border-ink-700">
          <table className="w-full min-w-[760px] text-left text-sm">
            <caption className="sr-only">Organizations and verification status</caption>
            <thead className="bg-ink-850 text-xs uppercase tracking-wider text-mist-400">
              <tr><th className="px-5 py-3">Organization</th><th className="px-5 py-3">Status</th><th className="px-5 py-3">Checked</th><th className="px-5 py-3">Donations</th><th className="px-5 py-3">Authorized</th></tr>
            </thead>
            <tbody className="divide-y divide-ink-700">
              {data!.map((o) => (
                <tr key={o.id} className="bg-ink-900/60 align-top">
                  <td className="px-5 py-4">
                    <ExternalLink href={o.official_url} className="font-semibold">{o.name}</ExternalLink>
                    <p className="mt-1 max-w-md text-mist-400">{o.description}</p>
                    {o.source_check_note && <p className="mt-1 max-w-md text-xs text-warn-400">{o.source_check_note}</p>}
                  </td>
                  <td className="px-5 py-4">
                    <StatusBadge status={o.verification_status === 'official_source_verified' ? 'source_verified' : o.verification_status === 'organization_verified' ? 'org_verified' : 'source_pending'} />
                  </td>
                  <td className="whitespace-nowrap px-5 py-4 text-mist-300">{formatDate(o.source_checked_at)}</td>
                  <td className="px-5 py-4">
                    {o.official_donation_url
                      ? <a href={o.official_donation_url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" className="inline-flex items-center gap-1 text-glow-300">Official page <ExtIcon className="size-3.5" /></a>
                      : <span className="text-mist-400">Not confirmed</span>}
                  </td>
                  <td className="px-5 py-4 text-mist-300">{o.veilcare_authorized ? 'Yes' : 'No'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-4 text-xs text-mist-400">Logos are intentionally not displayed to avoid implying endorsement.</p>
    </div>
  )
}
