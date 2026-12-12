# VEILCARE

**Privacy is a right. Helping is a choice.**

A privacy-first humanitarian platform on Zcash — built for Zcash Build Day Astana (19 Dec 2026).
*Privacy for people. Accountability for organizations.*

> Hackathon build. **Zcash testnet only. No real funds are processed.** Listed organizations are not partners and have not endorsed VEILCARE.

## What is real

| Feature | Implementation |
|---|---|
| Shielded payment requests | ZIP-321 URIs + locally rendered QR to an operator **testnet** address; Unified/Sapling address validation (Bech32m/Bech32, network check) |
| Payment confirmation | Operator-attested (txid recorded, audit-logged). Simulation mode for demo campaigns, labelled everywhere |
| VEIL ID | SD-JWT (IETF RFC 9901) issued with ES256, holder key binding with a non-extractable WebCrypto key, nonce replay protection, revocation. **Selective disclosure, not zero-knowledge.** |
| Charity directory | 6 real organizations, 9 real programs, each with official source URL and check date; 3 fictional `[DEMO]` campaigns |
| Transparency | SHA-256 hash-chained audit log with live verification; aggregate-only impact data; private receipt verification |

See [research/ZCASH_INTEGRATION.md](research/ZCASH_INTEGRATION.md) for what is **not** done yet and why.

## Run (Windows, PowerShell)

Requirements: Python 3.11+ (tested only on 3.15), Node 20+ (tested on 26).

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1
```

(`-ExecutionPolicy Bypass` applies only to that one command; Windows blocks local scripts by default.)

Manual alternative: in `backend/` run `python -m venv .venv`, `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`, `.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000`; in `frontend/` run `npm install` then `npm run dev`.

Open http://localhost:5173 (API docs: http://127.0.0.1:8000/docs).

Optional: copy `.env.example` to `backend/.env` (git-ignored) and set `VEILCARE_TESTNET_RECEIVE_ADDRESS` (your own testnet wallet's shielded address) and `VEILCARE_OPERATOR_TOKEN` to enable real testnet payment requests.

### Database schema (Phase E2.1)

The backend creates a new database from versioned migrations (`backend/migrations/`, SQLite only). At startup it only *checks* an existing database: if the database is not at the code's schema version, the backend stops with a message naming the next step. It never upgrades or adopts a database by itself.

A database created before E2.1 (for example an existing `backend/.data/veilcare.db`) has no schema version, so the backend will refuse to start on it until it is adopted. Adoption is explicit, makes a verified backup first and changes nothing except adding a version table. Stop the backend first:

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.db_admin status
.\.venv\Scripts\python.exe -m app.db_admin adopt-baseline
.\.venv\Scripts\python.exe -m app.db_admin adopt-baseline --confirm
```

The first two commands are read-only. Full procedure, backups and rollback: [docs/architecture/E2_OPERATIONS.md](docs/architecture/E2_OPERATIONS.md).

## Test

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\test.ps1
```

Backend: 16 pytest tests (Bech32m vectors, ZIP-321, donation flows, SD-JWT issuance/selective disclosure/tamper/replay/revocation, audit chain). Frontend: Vitest + Testing Library (amount parsing, browser SD-JWT presentation signatures, explorer rendering and error state).

## Layout

```
backend/    FastAPI app (app/), tests (tests/)
frontend/   React + Vite + TS + Tailwind (src/pages, src/components, src/lib)
docs/       product spec, architecture, privacy, threat model, plan, demo script
research/   Zcash, identity, charity sources (with verification results)
security/   security checklist
scripts/    setup / dev / test (PowerShell)
```

## Never
Seed phrases · private keys · ID documents · medical data · fabricated stats · implied partnerships · real money without written authorization.
