# Product Spec — VEILCARE MVP

**Tagline:** Privacy is a right. Helping is a choice.
**Event:** Zcash Build Day Astana, 19 December 2026.

## MVP scope (built)
| Page | Route | What it does |
|---|---|---|
| Landing | `/` | Value proposition, "what each party sees", honest capability list |
| Campaign Explorer | `/explore` | Search + category / region / listing-type filters, status legend, empty & error states |
| Campaign Details | `/campaigns/:id` | Status badges, official source + check date, milestones, progress (demo), donate or official-link CTA |
| Private Donation | `/donate/:id` | Amount → ZIP-321 QR (testnet) or labelled simulation → one-time private receipt |
| Wallet Connection | `/wallet` | No-seed-phrase warning, supported paths, live address checker |
| VEIL ID | `/veil-id` | Device key, demo issuance, selective presentation, server verification, revoke/delete |
| Beneficiary Privacy Center | `/beneficiary-privacy` | Rights, allowed claims, never-collected list |
| Organization Verification | `/organizations` | Verification ladder and per-organization status |
| Impact Dashboard | `/impact` | Live aggregates and demo campaign progress |
| Transparency Reports | `/transparency` | Receipt verification, audit-chain verification, audit log, source register |
| Privacy Settings | `/settings` | Local prefs, saved receipts, erase local data |
| About | `/about` | Real vs. limited, principles, standards |

## Out of scope (stated in UI)
Real-money processing, mainnet, partnerships, ZK proofs, automated chain scanning, browser wallet integration, accounts.
