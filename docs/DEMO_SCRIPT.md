# Demo Script (≈5 minutes)

1. **Landing (30s)** — "Privacy for people, accountability for organizations." Point at "What each party sees" and the honest ✓/✗ list.
2. **Explorer (45s)** — Filter Kazakhstan. Open *UNHCR Sudan Emergency*: "Source check pending" — we show it because our bot was blocked, and we say so. Note: no donate button; link to the official page. *No organization is a VEILCARE partner.*
3. **Demo donation (75s)** — Open *[DEMO] Steppe Village Water Points* → Start testnet donation.
   - If a testnet address is configured: show the ZIP-321 QR, pay from the testnet wallet, then confirm with the operator call (below) and watch status flip.
   - Otherwise: run the labelled simulation. Show the one-time receipt code; verify it on Transparency.
4. **VEIL ID (75s)** — Issue a credential (key generated in-browser, non-extractable). Disclose only "Age over 18" + "Eligible program". Show "Verified by the server" and the "Stayed hidden" column. Say clearly: *selective disclosure, not ZK*. Then click Revoke and verify again → rejected as revoked. (Replay protection is covered by the test suite.)
5. **Transparency (45s)** — "Chain intact", audit log entries for each action — with no personal data.
6. **Close (30s)** — Roadmap: automated UFVK confirmation, WebZjs wallet, ZK predicates, partner onboarding.

### Operator confirmation (testnet)
```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/operator/donations/<INTENT_ID>/confirm -Headers @{Authorization="Bearer $env:VEILCARE_OPERATOR_TOKEN"} -ContentType 'application/json' -Body '{"txid":"<64-hex txid>"}'
```

### Reset demo data
Stop the backend, delete `backend/.data/veilcare.db`, start again (issuer key is kept).
