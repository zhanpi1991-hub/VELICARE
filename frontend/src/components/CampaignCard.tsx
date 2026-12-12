import { ArrowUpRight, Droplets, GraduationCap, HeartPulse, Leaf, LifeBuoy, Users } from 'lucide-react'
import { Link } from 'react-router-dom'
import { CATEGORY_LABEL } from '../lib/format'
import type { Campaign, Category } from '../lib/types'
import { StatusBadge, campaignStatuses } from './StatusBadge'

export const CATEGORY_ICON: Record<Category, typeof Droplets> = {
  clean_water: Droplets,
  education: GraduationCap,
  medical_aid: HeartPulse,
  environment: Leaf,
  disaster_relief: LifeBuoy,
  humanitarian: Users,
}

export function CampaignCard({ c }: { c: Campaign }) {
  const Icon = CATEGORY_ICON[c.category]
  const demo = c.listing_type === 'demonstration'
  return (
    <Link
      to={`/campaigns/${c.id}`}
      className={`card group flex h-full flex-col p-6 transition-colors hover:border-veil-500/60 ${demo ? 'border-dashed' : ''}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className={`rounded-xl border p-2.5 ${demo ? 'border-veil-500/40 text-veil-300' : 'border-ink-600 text-glow-300'}`}>
          <Icon className="size-5" aria-hidden />
        </div>
        <ArrowUpRight className="size-5 text-mist-400 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-veil-300" aria-hidden />
      </div>
      <p className="mt-5 text-xs font-medium uppercase tracking-wider text-mist-400">
        {CATEGORY_LABEL[c.category]} · {c.region}
      </p>
      <h3 className="mt-1.5 font-display text-xl leading-snug">{c.title}</h3>
      {c.organization && <p className="mt-1 text-sm text-mist-300">{c.organization.name}</p>}
      <p className="mt-3 line-clamp-3 flex-1 text-sm leading-relaxed text-mist-300">{c.summary}</p>
      <div className="mt-5 flex flex-wrap gap-2">
        {campaignStatuses(c).map((s) => <StatusBadge key={s} status={s} />)}
      </div>
    </Link>
  )
}
