import { Card, ExternalLink, LinkButton, PageHeader } from '../components/ui'

const STACK = [
  { area: 'Payments', real: 'ZIP-321 payment URIs, Bech32/Bech32m address validation, Zcash testnet', limit: 'Confirmation is operator-attested; automated viewing-key scanning is planned' },
  { area: 'Identity', real: 'SD-JWT (RFC 9901), ES256, holder key binding, nonce replay protection, revocation', limit: 'Selective disclosure, not zero-knowledge; demo issuer only' },
  { area: 'Directory', real: 'Real organizations with official source URLs checked on a recorded date', limit: 'No partnerships; real listings are informational only' },
  { area: 'Transparency', real: 'SHA-256 hash-chained audit log, live chain verification', limit: 'Chain heads are not yet anchored externally' },
]

export default function About() {
  return (
    <div className="max-w-5xl">
      <PageHeader eyebrow="About VEILCARE" title="Privacy is a right. Helping is a choice.">
        VEILCARE is a hackathon project for Zcash Build Day Astana (December 2026). It explores how humanitarian giving can
        protect the privacy of donors and beneficiaries while holding organizations to a higher standard of accountability.
      </PageHeader>

      <Card className="overflow-x-auto">
        <table className="w-full min-w-[680px] text-left text-sm">
          <caption className="sr-only">What is real and what is limited</caption>
          <thead className="text-xs uppercase tracking-wider text-mist-400"><tr><th className="px-6 py-4">Area</th><th className="px-6 py-4">Real in this build</th><th className="px-6 py-4">Limitation</th></tr></thead>
          <tbody className="divide-y divide-ink-700">
            {STACK.map((s) => (
              <tr key={s.area} className="align-top"><td className="px-6 py-4 font-semibold text-mist-100">{s.area}</td><td className="px-6 py-4 text-mist-300">{s.real}</td><td className="px-6 py-4 text-mist-400">{s.limit}</td></tr>
            ))}
          </tbody>
        </table>
      </Card>

      <div className="mt-10 grid gap-6 md:grid-cols-2">
        <Card className="p-6">
          <h2 className="font-display text-xl">Principles</h2>
          <ul className="mt-4 space-y-2 text-sm text-mist-300">
            <li>• We never ask for seed phrases, private keys, IDs or medical records.</li>
            <li>• We never invent statistics, stories, partnerships or badges.</li>
            <li>• Demonstration data is always labelled as such.</li>
            <li>• Real money only moves to organizations that authorize it in writing.</li>
          </ul>
        </Card>
        <Card className="p-6">
          <h2 className="font-display text-xl">Standards we build on</h2>
          <ul className="mt-4 space-y-2 text-sm">
            <li><ExternalLink href="https://zips.z.cash/zip-0321">ZIP-321 — Payment Request URIs</ExternalLink></li>
            <li><ExternalLink href="https://zips.z.cash/zip-0316">ZIP-316 — Unified Addresses</ExternalLink></li>
            <li><ExternalLink href="https://www.rfc-editor.org/rfc/rfc9901">RFC 9901 — Selective Disclosure for JWTs</ExternalLink></li>
            <li><ExternalLink href="https://www.w3.org/TR/vc-data-model-2.0/">W3C Verifiable Credentials Data Model 2.0</ExternalLink></li>
          </ul>
        </Card>
      </div>

      <div className="mt-10 flex flex-wrap gap-3">
        <LinkButton to="/explore">Explore listings</LinkButton>
        <LinkButton to="/beneficiary-privacy" variant="secondary">Beneficiary privacy</LinkButton>
      </div>
    </div>
  )
}
