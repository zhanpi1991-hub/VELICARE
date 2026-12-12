# Identity Technology Research

_Researched 2026-12-12._

## Options considered

| Option | Maturity | Real crypto in MVP? | Effort | Verdict |
|---|---|---|---|---|
| **SD-JWT (RFC 9901, Nov 2025)** via `sd-jwt` 0.10.4 (reference impl. by the RFC author, OpenWallet Foundation Labs) + `jwcrypto` | IETF Proposed Standard | Yes — ES256 signatures, salted-hash disclosures, key binding | ~1 day | **Implemented** |
| W3C VC Data Model 2.0 with BBS signatures (Data Integrity `bbs-2023`) | W3C Recommendation (DM 2.0); BBS cryptosuite maturity **VERIFY** | Possible, but Python BBS libraries are thin | 3+ days | Roadmap — unlinkable presentations |
| ZK predicates (Circom/snarkjs, Noir, Semaphore) | Mature tooling, heavy setup | Possible | 3–5 days per circuit | Roadmap — e.g. "age ≥ 18" without revealing a value |
| Custom scheme | — | — | — | **Rejected** (never invent crypto) |

Sources: [RFC 9901](https://www.rfc-editor.org/rfc/rfc9901), [datatracker](https://datatracker.ietf.org/doc/rfc9901/), [W3C VC DM 2.0](https://www.w3.org/TR/vc-data-model-2.0/).

## What VEIL ID does

1. Browser generates a **non-extractable** P-256 key (WebCrypto) stored in IndexedDB.
2. Demo issuer signs an SD-JWT (`typ: dc+sd-jwt`, `vct` = VEILCARE eligibility type) with every claim selectively disclosable, decoy digests added, `cnf` bound to the holder key. The server stores only `jti`, type and dates.
3. Verifier issues a one-time nonce (10-minute TTL). Browser builds the presentation and signs a KB-JWT over `nonce`, `aud`, `iat`, `sd_hash`.
4. Server verifies issuer signature (alg pinned to ES256), disclosure digests, KB-JWT signature/aud/nonce/sd_hash, `exp`/`iat` (the library leaves these to the caller — enforced in `sdjwt_service.py`), credential type, and revocation.

Verified end-to-end: browser-signed presentations are accepted by the Python reference verifier; tests cover tampering, wrong holder key, replay and revocation.

## Honest limits
- **Not zero-knowledge.** Disclosed values are revealed in clear; hidden ones stay salted hashes.
- **Linkability.** The same SD-JWT presented twice is linkable by issuer signature. Mitigation: batch-issue single-use credentials, or BBS.
- **Demo issuer.** Keys live in `backend/.data/` on the server. A real deployment needs issuer governance (who may attest eligibility) and key management (HSM).
- **Revocation** is a server lookup by `jti` (privacy cost: the verifier is the server). Production: status lists (IETF Token Status List).
