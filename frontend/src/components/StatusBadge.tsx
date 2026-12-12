import { BadgeCheck, CircleDashed, FlaskConical, Handshake, Info, ShieldCheck } from 'lucide-react'
import type { Campaign } from '../lib/types'

export type Status = 'source_verified' | 'source_pending' | 'org_verified' | 'partner_authorized' | 'informational' | 'demo'

const META: Record<Status, { label: string; cls: string; Icon: typeof Info; help: string }> = {
  source_verified: {
    label: 'Official source verified', cls: 'border-ok-400/35 text-ok-400 bg-ok-400/5', Icon: BadgeCheck,
    help: 'The linked official page was fetched and matched on the date shown.',
  },
  source_pending: {
    label: 'Source check pending', cls: 'border-warn-400/40 text-warn-400 bg-warn-400/5', Icon: CircleDashed,
    help: 'Automated check could not confirm the page. Needs manual verification.',
  },
  org_verified: {
    label: 'Organization verified', cls: 'border-glow-400/35 text-glow-300 bg-glow-400/5', Icon: ShieldCheck,
    help: 'Organization identity confirmed through a documented verification process.',
  },
  partner_authorized: {
    label: 'Partner authorized', cls: 'border-veil-400/40 text-veil-300 bg-veil-500/10', Icon: Handshake,
    help: 'Organization has given VEILCARE written authorization to process donations.',
  },
  informational: {
    label: 'Informational listing', cls: 'border-mist-400/30 text-mist-300 bg-ink-800', Icon: Info,
    help: 'Not a VEILCARE partner. Donate only through the official website.',
  },
  demo: {
    label: 'Demonstration only', cls: 'border-veil-400/50 text-veil-300 bg-veil-500/10 border-dashed', Icon: FlaskConical,
    help: 'Fictional scenario. Testnet or simulated funds only — no real value.',
  },
}

export function StatusBadge({ status, compact }: { status: Status; compact?: boolean }) {
  const m = META[status]
  return (
    <span title={m.help} className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${m.cls}`}>
      <m.Icon className="size-3.5" aria-hidden />
      {compact ? m.label.split(' ')[0] : m.label}
    </span>
  )
}

export function campaignStatuses(c: Campaign): Status[] {
  const out: Status[] = []
  if (c.listing_type === 'demonstration') out.push('demo')
  if (c.source_status === 'official_source_verified') out.push('source_verified')
  if (c.source_status === 'source_check_pending') out.push('source_pending')
  if (c.organization?.verification_status === 'organization_verified') out.push('org_verified')
  if (c.listing_type === 'partner_authorized' && c.organization?.veilcare_authorized) out.push('partner_authorized')
  if (c.listing_type === 'informational') out.push('informational')
  return out
}

export const STATUS_LEGEND = Object.entries(META).map(([key, m]) => ({ key: key as Status, ...m }))
