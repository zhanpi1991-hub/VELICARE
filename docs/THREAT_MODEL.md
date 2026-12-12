# Threat Model (MVP)

| # | Threat | Mitigation in build | Residual / TODO |
|---|---|---|---|
| T1 | Phishing for seed phrases via a fake "verify wallet" step | No flow asks for keys; explicit warning on Wallet page; server rejects private JWKs | User education |
| T2 | Payment request points to wrong / mainnet address | Address checksum + network validated; mainnet refused | Operator must control the configured address |
| T3 | Fake organization or implied endorsement | Status ladder; no logos; "not partners" disclaimer; donations refused for informational listings | Manual review process for Level 2 |
| T4 | Fabricated stats | Impact page computes from DB only; real orgs show no figures | — |
| T5 | Credential forgery | ES256 issuer signature; alg pinned; vct + iss checked | Issuer key on disk — HSM in production |
| T6 | Presentation replay | One-time nonce, 10-min TTL, marked used before verification | — |
| T7 | Stolen credential presented by another device | Key binding to non-extractable holder key | Device compromise |
| T8 | Disclosure tampering | Digest check by `sd-jwt`; sd_hash in KB-JWT | — |
| T9 | Audit-log tampering by DB admin | SHA-256 hash chain + live verification | Full rewrite of the chain undetectable without external anchoring (roadmap: anchor heads in a Zcash memo) |
| T10 | Operator confirms a payment that never happened | Audit entry with txid; txid uniqueness | Automated UFVK scanning (roadmap) |
| T11 | Receipt token guessing | 192-bit random token; only hash stored | — |
| T12 | Unauthorized operator calls | Bearer token, constant-time compare; disabled when unset | Rate limiting |
| T13 | XSS | React escaping; only QR SVG from `qrcode` uses innerHTML (library output, no user HTML) | CSP header at deploy |
| T14 | Anyone revoking a credential | Requires the random `jti`, held only by the holder | Signed revocation requests |
| T15 | DoS / spam intents | Pydantic limits | Rate limiting at deploy |
