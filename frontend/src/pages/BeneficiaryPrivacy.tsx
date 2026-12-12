import { Ban, Check, Database, Lock, UserX } from 'lucide-react'
import { Card, LinkButton, PageHeader, useAsync } from '../components/ui'
import { api } from '../lib/api'

const RIGHTS = [
  { Icon: UserX, title: 'No public profile', text: 'Beneficiaries never appear by name, photo or story anywhere on VEILCARE. Campaigns describe needs, not people.' },
  { Icon: Lock, title: 'You hold your credential', text: 'Your VEIL ID credential lives on your device. You choose which claims each verifier sees, every time.' },
  { Icon: Database, title: 'No claim storage', text: 'The server keeps a credential ID and dates for revocation — never the values you were issued.' },
  { Icon: Ban, title: 'Revocable and deletable', text: 'Revoke a credential at any time and delete the key and credential from your device in one step.' },
]

export default function BeneficiaryPrivacy() {
  const schema = useAsync(() => api.identitySchema(), [])
  return (
    <div>
      <PageHeader eyebrow="Beneficiary privacy center" title="Help should never cost someone their privacy">
        People receiving aid are often the most exposed: displaced, ill, or at risk. VEILCARE is designed so that proving
        eligibility does not mean handing over an identity.
      </PageHeader>

      <div className="grid gap-5 sm:grid-cols-2">
        {RIGHTS.map(({ Icon, title, text }) => (
          <Card key={title} className="p-6">
            <Icon className="size-6 text-veil-300" aria-hidden />
            <h2 className="mt-4 font-display text-xl">{title}</h2>
            <p className="mt-2 text-sm leading-relaxed text-mist-300">{text}</p>
          </Card>
        ))}
      </div>

      <div className="mt-10 grid gap-6 lg:grid-cols-2">
        <Card className="p-6">
          <h2 className="font-display text-xl">What a credential may contain</h2>
          <ul className="mt-4 space-y-2 text-sm">
            {Object.entries(schema.data?.claims ?? {}).map(([k, v]) => (
              <li key={k} className="flex items-start gap-2"><Check className="mt-0.5 size-4 shrink-0 text-ok-400" /><span><span className="font-mono text-mist-100">{k}</span> <span className="text-mist-400">— {Array.isArray(v) ? v.join(' / ') : String(v)}</span></span></li>
            ))}
            {schema.error && <li className="text-risk-400">{schema.error}</li>}
          </ul>
        </Card>
        <Card className="p-6">
          <h2 className="font-display text-xl">What VEILCARE never collects</h2>
          <ul className="mt-4 grid grid-cols-2 gap-2 text-sm">
            {(schema.data?.never_collected ?? []).map((k) => (
              <li key={k} className="flex items-center gap-2 text-mist-300"><Ban className="size-4 text-risk-400" />{k}</li>
            ))}
          </ul>
          <p className="mt-4 text-xs text-mist-400">Children's information is never published. Demonstration campaigns contain no real people.</p>
        </Card>
      </div>

      <div className="mt-10 flex flex-wrap gap-3">
        <LinkButton to="/veil-id">Open VEIL ID</LinkButton>
        <LinkButton to="/settings" variant="secondary">Manage local data</LinkButton>
      </div>
    </div>
  )
}
