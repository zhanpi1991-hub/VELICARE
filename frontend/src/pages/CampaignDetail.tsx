import { ArrowLeft, CalendarCheck2, ExternalLink as ExtIcon, FileText, Flag } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { ProgressBlock } from '../components/Progress'
import { StatusBadge, campaignStatuses } from '../components/StatusBadge'
import { Card, ErrorState, ExternalLink, LinkButton, Loading, Notice, useAsync } from '../components/ui'
import { api } from '../lib/api'
import { CATEGORY_LABEL, formatDate } from '../lib/format'

export default function CampaignDetail() {
  const { id = '' } = useParams()
  const { data: c, error, loading, reload } = useAsync(() => api.campaign(id), [id])

  if (loading && !c) return <Loading label="Loading campaign" />
  if (error || !c) return <ErrorState message={error ?? 'Not found'} onRetry={reload} />

  const demo = c.listing_type === 'demonstration'

  return (
    <div className="animate-rise">
      <Link to="/explore" className="mb-8 inline-flex items-center gap-1.5 text-sm text-mist-300 hover:text-mist-100">
        <ArrowLeft className="size-4" /> All listings
      </Link>

      <div className="grid gap-10 lg:grid-cols-[1fr_380px]">
        <div>
          <p className="eyebrow">{CATEGORY_LABEL[c.category]} · {c.region}</p>
          <h1 className="mt-3 font-display text-4xl font-medium tracking-tight sm:text-5xl">{c.title}</h1>
          <div className="mt-5 flex flex-wrap gap-2">{campaignStatuses(c).map((s) => <StatusBadge key={s} status={s} />)}</div>
          <p className="mt-6 max-w-2xl text-lg leading-relaxed text-mist-300">{c.summary}</p>

          {demo && (
            <div className="mt-8">
              <Notice tone="demo" title="Fictional demonstration campaign">
                This scenario is invented for the hackathon demo. It contains no real community, people or organization
                and accepts only Zcash testnet funds (TAZ) or clearly labelled simulated donations.
              </Notice>
            </div>
          )}

          {c.progress && (
            <Card className="mt-8 p-6">
              <h2 className="mb-5 font-display text-xl">Campaign progress</h2>
              <ProgressBlock p={c.progress} />
            </Card>
          )}

          <section className="mt-10">
            <h2 className="font-display text-2xl">Updates & milestones</h2>
            {c.updates.length === 0 ? (
              <p className="mt-4 text-sm text-mist-400">
                {demo ? 'No updates yet.' : 'VEILCARE does not publish updates for informational listings. See the official source for current reporting.'}
              </p>
            ) : (
              <ol className="mt-6 space-y-6 border-l border-ink-600 pl-6">
                {c.updates.map((u, i) => (
                  <li key={i} className="relative">
                    <span className="absolute -left-[31px] top-1 flex size-4 items-center justify-center rounded-full border border-veil-400 bg-ink-950">
                      <span className="size-1.5 rounded-full bg-veil-400" />
                    </span>
                    <p className="flex items-center gap-2 text-xs uppercase tracking-wider text-mist-400">
                      {u.kind === 'milestone' ? <Flag className="size-3.5" /> : <FileText className="size-3.5" />}
                      {u.kind} · {formatDate(u.date)} {u.is_demo && <span className="text-veil-300">· fictional</span>}
                    </p>
                    <p className="mt-1 font-semibold text-mist-100">{u.title}</p>
                    <p className="mt-1 text-sm text-mist-300">{u.body}</p>
                    {u.evidence_url && <ExternalLink href={u.evidence_url} className="mt-1 inline-block text-sm">Evidence</ExternalLink>}
                  </li>
                ))}
              </ol>
            )}
          </section>
        </div>

        <aside className="space-y-5 lg:sticky lg:top-24 lg:self-start">
          <Card className="p-6">
            {c.accepts_veilcare_donations ? (
              <>
                <h2 className="font-display text-xl">Give privately</h2>
                <p className="mt-2 text-sm text-mist-300">Testnet donation via a shielded Zcash payment request, or a labelled simulation.</p>
                <LinkButton to={`/donate/${c.id}`} className="mt-5 w-full">Start testnet donation</LinkButton>
              </>
            ) : (
              <>
                <h2 className="font-display text-xl">How to support</h2>
                <p className="mt-2 text-sm text-mist-300">
                  VEILCARE does not accept donations for this organization — it has not authorized us to. Please give
                  directly through its official channel.
                </p>
                {c.organization?.official_donation_url ? (
                  <a href={c.organization.official_donation_url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer"
                    className="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-ink-600 bg-ink-850 px-4 py-2.5 text-sm font-semibold text-mist-100 hover:border-veil-500/70">
                    Official donation page <ExtIcon className="size-4" />
                  </a>
                ) : c.organization ? (
                  <a href={c.organization.official_url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer"
                    className="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-ink-600 bg-ink-850 px-4 py-2.5 text-sm font-semibold text-mist-100 hover:border-veil-500/70">
                    Official website <ExtIcon className="size-4" />
                  </a>
                ) : null}
              </>
            )}
          </Card>

          <Card className="p-6">
            <h2 className="font-display text-xl">Source & verification</h2>
            <dl className="mt-4 space-y-3 text-sm">
              {c.organization && (
                <div><dt className="text-mist-400">Organization</dt><dd className="text-mist-100"><ExternalLink href={c.organization.official_url}>{c.organization.name}</ExternalLink></dd></div>
              )}
              <div>
                <dt className="text-mist-400">Official source</dt>
                <dd className="break-all">{c.source_url ? <ExternalLink href={c.source_url}>{c.source_url.replace(/^https:\/\//, '')}</ExternalLink> : <span className="text-mist-300">None — fictional scenario</span>}</dd>
              </div>
              <div className="flex gap-6">
                <div><dt className="text-mist-400">Checked</dt><dd className="flex items-center gap-1.5 text-mist-100"><CalendarCheck2 className="size-3.5" />{formatDate(c.source_checked_at)}</dd></div>
                <div><dt className="text-mist-400">Published</dt><dd className="text-mist-100">{c.source_published_at ? formatDate(c.source_published_at) : 'Not stated'}</dd></div>
              </div>
              <div><dt className="text-mist-400">VEILCARE authorization</dt><dd className="text-mist-100">{c.organization?.veilcare_authorized ? 'Written authorization on file' : 'None'}</dd></div>
              {(c.source_check_note || c.organization?.source_check_note) && (
                <div><dt className="text-mist-400">Note</dt><dd className="text-mist-300">{c.source_check_note ?? c.organization?.source_check_note}</dd></div>
              )}
            </dl>
          </Card>
        </aside>
      </div>
    </div>
  )
}
