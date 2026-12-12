# Security Checklist

## Non-negotiables (verified in code)
- [x] No seed phrase / private key fields anywhere; private JWKs rejected by the issuer (`parse_holder_jwk`).
- [x] No custom cryptography: Bech32/Bech32m per BIP-173/350, SHA-256, ES256 via `jwcrypto`, SD-JWT via `sd-jwt` reference impl., WebCrypto in browser.
- [x] "Zero-knowledge" is not claimed; UI states selective disclosure.
- [x] Simulated donations labelled everywhere and counted separately; no payment URI generated for them.
- [x] Real organizations cannot receive donation intents (HTTP 409) and are marked not authorized.
- [x] No fabricated stats; real organizations show no figures.
- [x] Demo campaigns fictional, `[DEMO]`-prefixed, contain no people or medical data.
- [x] No passports, ID scans or medical documents collected.
- [x] Mainnet addresses refused; testnet only.

## Secrets
- [x] `.env`, `backend/.data/` (DB + issuer key) git-ignored; `.env.example` has no values.
- [x] Operator endpoint disabled when `VEILCARE_OPERATOR_TOKEN` is empty; constant-time compare.

## Before any public deployment
- [ ] HTTPS + CSP + HSTS headers
- [ ] Rate limiting on intent creation, challenges and receipt verification
- [ ] `--no-access-log` (or IP-scrubbed logs)
- [ ] Issuer key in an HSM / KMS; key rotation and JWKS `kid` handling
- [ ] External anchoring of audit chain heads
- [ ] Manual verification workflow + records for "Organization verified"
- [ ] Written authorization + verified receiving address before any `partner_authorized` listing
- [ ] Dependency audit (`pip-audit`, `npm audit`)
