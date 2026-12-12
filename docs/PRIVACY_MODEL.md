# Privacy Model

**Privacy for people. Accountability for organizations.**

| Party | VEILCARE stores | VEILCARE never stores |
|---|---|---|
| Donor | campaign, amount, random reference, SHA-256(receipt token), timestamps, txid (testnet, operator-entered) | name, email, account, wallet address, keys, IP logs (the app writes none; uvicorn's default access log prints IPs to the console and is not persisted — disable with `--no-access-log` in production) |
| Beneficiary | credential `jti`, type, issue/expiry dates, revoked flag | any claim value, name, DOB, ID numbers, documents, medical data, photos, exact address |
| Organization | public name, URLs, description, verification status and dates | — (organizations are public by design) |
| Audit log | action, actor role, subject id, non-personal detail (e.g. claim *names* disclosed, never values) | personal data |

## Browser-local data
- VEIL ID holder key: non-extractable WebCrypto key in IndexedDB.
- VEIL ID credential: localStorage (contains claim values; deletable from Privacy settings).
- Preferences and (opt-in) saved receipts: localStorage.

## Public interfaces
Only aggregates are exposed: per-campaign totals and counts, intent counts by status. There is no endpoint that lists donations.
`GET /api/donations/intents/{id}` returns a single intent to whoever knows its random UUID (the donor's own browser).

## Known privacy limits
- SD-JWT presentations of the same credential are linkable (see identity research).
- The operator's receiving wallet sees incoming amounts and memos for testnet payments.
- Timing correlation between intent creation and on-chain transactions is possible for a network observer who also watches the API.
