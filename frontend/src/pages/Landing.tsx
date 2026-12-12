import { ArrowRight, Eye, EyeOff, FileCheck2, Fingerprint, Scale, ShieldCheck, Wallet } from 'lucide-react'
import { Link } from 'react-router-dom'
import { CampaignCard } from '../components/CampaignCard'
import { LinkButton, useAsync } from '../components/ui'
import { api } from '../lib/api'

const PILLARS = [
  { Icon: Fingerprint, title: 'Private identity', to: '/veil-id', text: 'Beneficiaries prove only what a program needs — "over 18", "eligible for clean-water support" — using selective-disclosure credentials. No profiles, no documents.' },
  { Icon: Wallet, title: 'Shielded giving', to: '/wallet', text: 'Donations are standard Zcash ZIP-321 payment requests. Your own wallet signs them. VEILCARE never touches keys or seed phrases.' },
  { Icon: ShieldCheck, title: 'Verified sources', to: '/organizations', text: 'Every real organization links to the exact official page it came from, with the date we checked it — and an honest status when we could not.' },
  { Icon: Scale, title: 'Accountable records', to: '/transparency', text: 'A hash-chained public audit log records what VEILCARE did, without recording who donated or who was helped.' },
]

export default function Landing() {
  const { data } = useAsync(() => api.campaigns(), [])
  const featured = (data ?? []).filter((c) => c.source_status === 'official_source_verified').slice(0, 3)

  return (
    <div className="space-y-28">
      <section className="animate-rise grid items-center gap-12 pt-4 lg:grid-cols-[1.15fr_0.85fr]">
        <div>
          <p className="eyebrow">Privacy-first humanitarian giving · Built on Zcash</p>
          <h1 className="mt-5 font-display text-5xl font-medium leading-[1.05] tracking-tight sm:text-6xl lg:text-7xl">
            Privacy for people.<br />
            <span className="bg-gradient-to-r from-veil-300 to-glow-300 bg-clip-text text-transparent">Accountability</span> for organizations.
          </h1>
          <p className="mt-6 max-w-xl text-lg leading-relaxed text-mist-300">
            VEILCARE connects donors with verified humanitarian work while keeping the people on both sides private.
            Donors give through shielded Zcash. Beneficiaries prove eligibility without exposing who they are.
          </p>
          <div className="mt-9 flex flex-wrap gap-3">
            <LinkButton to="/explore">Explore causes <ArrowRight className="size-4" /></LinkButton>
            <LinkButton to="/veil-id" variant="secondary">Try VEIL ID</LinkButton>
          </div>
        </div>

        <div className="card relative overflow-hidden p-7" aria-label="What each party sees">
          <p className="eyebrow">What each party sees</p>
          <ul className="mt-6 space-y-5 text-sm">
            {[
              { who: 'The public', sees: 'Organization, official source, campaign milestones, aggregate totals', Icon: Eye, tone: 'text-glow-300' },
              { who: 'VEILCARE', sees: 'An amount and a random reference — never a donor name, key or wallet balance', Icon: EyeOff, tone: 'text-veil-300' },
              { who: 'A program verifier', sees: 'Only the credential claims the beneficiary chooses to reveal', Icon: FileCheck2, tone: 'text-veil-300' },
              { who: 'Blockchain observers', sees: 'Shielded transactions: no sender, receiver or amount', Icon: EyeOff, tone: 'text-veil-300' },
            ].map(({ who, sees, Icon, tone }) => (
              <li key={who} className="flex gap-4">
                <Icon className={`mt-0.5 size-5 shrink-0 ${tone}`} aria-hidden />
                <div><p className="font-semibold text-mist-100">{who}</p><p className="text-mist-300">{sees}</p></div>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section>
        <div className="veil-rule mb-14" />
        <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-4">
          {PILLARS.map(({ Icon, title, text, to }) => (
            <Link key={title} to={to} className="card group p-6 transition-colors hover:border-veil-500/60">
              <Icon className="size-6 text-veil-300" aria-hidden />
              <h2 className="mt-5 font-display text-xl">{title}</h2>
              <p className="mt-2 text-sm leading-relaxed text-mist-300">{text}</p>
              <span className="mt-4 inline-flex items-center gap-1 text-sm font-semibold text-glow-300">Learn more <ArrowRight className="size-3.5 transition-transform group-hover:translate-x-0.5" /></span>
            </Link>
          ))}
        </div>
      </section>

      {featured.length > 0 && (
        <section>
          <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
            <div>
              <p className="eyebrow">Real programs, official sources</p>
              <h2 className="mt-2 font-display text-3xl">Humanitarian work you can verify</h2>
            </div>
            <Link to="/explore" className="text-sm font-semibold text-glow-300 hover:text-glow-400">View all listings →</Link>
          </div>
          <div className="grid gap-5 md:grid-cols-3">
            {featured.map((c) => <CampaignCard key={c.id} c={c} />)}
          </div>
          <p className="mt-5 text-xs text-mist-400">These organizations are listed for information only. They are not VEILCARE partners; donate to them through their official websites.</p>
        </section>
      )}

      <section className="card grid gap-8 p-8 md:grid-cols-3 md:p-12">
        <div className="md:col-span-2">
          <p className="eyebrow">Honest by design</p>
          <h2 className="mt-2 font-display text-3xl">What this hackathon build does — and does not — do</h2>
          <ul className="mt-6 grid gap-3 text-sm text-mist-300 sm:grid-cols-2">
            <li>✓ Real SD-JWT credentials (RFC 9901), verified with ES256 signatures</li>
            <li>✓ Real ZIP-321 payment requests for Zcash testnet</li>
            <li>✓ Real, source-linked organization listings</li>
            <li>✓ Tamper-evident audit log</li>
            <li>✗ No real money is processed</li>
            <li>✗ No zero-knowledge proofs yet — selective disclosure only</li>
            <li>✗ Testnet payments are confirmed by an operator, not auto-scanned</li>
            <li>✗ No organization has partnered with VEILCARE</li>
          </ul>
        </div>
        <div className="flex flex-col justify-center gap-3">
          <LinkButton to="/about" variant="secondary">Read the full model</LinkButton>
          <LinkButton to="/explore?type=demonstration">Try a testnet donation</LinkButton>
        </div>
      </section>
    </div>
  )
}
