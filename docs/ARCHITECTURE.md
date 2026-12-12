# Architecture

```
Browser (React + Vite + TS + Tailwind)                    FastAPI backend (Python)
├─ Pages (12) ─────────── /api/* (Vite proxy) ──────────► routers/
│                                                          ├─ campaigns.py     directory, filters, progress
├─ lib/veilid.ts  WebCrypto P-256 holder key (IndexedDB)   ├─ donations.py     intents, simulation, operator confirm, receipts
│                 SD-JWT presentation + KB-JWT             ├─ identity.py      issue / challenge / verify / revoke
├─ lib/prefs.ts   local-only privacy prefs & receipts      └─ transparency.py  impact aggregates, audit log + verify
└─ QR rendered locally (qrcode)                            services/
                                                           ├─ zcash/address.py  Bech32/Bech32m (BIP-173/350), HRP/network
Donor's own Zcash wallet ◄── ZIP-321 URI / QR              ├─ zcash/zip321.py   payment URIs
   (signs locally; VEILCARE never sees keys)               ├─ zcash/adapters.py PaymentAdapter: Simulated | TestnetManual
                                                           ├─ identity/sdjwt_service.py  sd-jwt + jwcrypto (ES256)
                                                           └─ audit.py          SHA-256 hash-chained log
                                                          SQLAlchemy 2 → SQLite (backend/.data/), PostgreSQL-compatible
```

## Key decisions
- **Payment adapter seam.** `PaymentAdapter.create_request()` returns mode, network, address, URI and confirmation method. Adding automated UFVK scanning means one new adapter plus a background job that flips intents to `confirmed`.
- **Privacy by schema.** No table has a column that could hold a donor or beneficiary identity. Receipt tokens are stored as SHA-256 hashes; credentials store only `jti`/dates.
- **Honest data model.** `listing_type` (informational / demonstration / partner_authorized), `source_status`, `veilcare_authorized` and `accepts_veilcare_donations` are enforced server-side: the API refuses donation intents for non-accepting listings and simulations for non-demo listings.
- **No third-party requests from the UI.** Fonts bundled; QR generated locally; external links use `noopener noreferrer` and `referrerPolicy=no-referrer`.
- **No accounts.** Operator actions use a bearer token compared in constant time.

## Data flow: donation
1. `POST /api/donations/intents {campaign_id, amount_zat, mode}` → random reference + receipt token (returned once; hash stored).
2. Testnet: wallet pays ZIP-321 URI; memo carries the reference. Operator confirms with txid. Simulated: user presses "Simulate confirmation".
3. Progress aggregates confirmed intents, keeping `testnet_manual` and `simulated` totals separate.

## Data flow: VEIL ID
See `research/IDENTITY_TECHNOLOGY.md`.
