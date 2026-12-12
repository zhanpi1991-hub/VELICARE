# Zcash Integration Research

_Researched 2026-12-12. Web sources listed per item. Items marked **VERIFY** were not confirmed from official sources during this session._

## Ecosystem state (late 2026)

| Component | Status | Source |
|---|---|---|
| **zcashd** | End of support — halted at block 3,417,100 on **18 July 2026** (did not support NU6.3). Do not build on it. | [ZecHub migration guide](https://zechub.wiki/guides/migration-guide-zcashd-to-zebrad-zallet), [Tatum changelog](https://docs.tatum.io/changelog/zcash-zcashd-end-of-life-migration-to-zebrad) |
| **Zebra (zebrad)** | Zcash Foundation's Rust full node. Maintained (4.2.0 reported March 2026). No wallet. | [Z3 updates forum](https://forum.zcashcommunity.com/t/zcash-z3-updates-formerly-zcashd-deprecation/48965) |
| **Zallet** | zcashd's wallet replacement, built to work with Zebra. Last reports: **alpha** — no stable release confirmed. **VERIFY** before use. | same |
| **lightwalletd / Zaino** | Light-client gRPC servers. Public testnet endpoint `testnet.zec.rocks:443`; Zaino testnet instance flagged experimental. | [ZecHub lightwallet nodes](https://zechub.wiki/zcash-tech/lightwallet-nodes) |
| **zcash-devtool** | ECC CLI wallet for developers; supports testnet (`-n test`), `sync`, `balance`, `list-tx`. Exact viewing-key import flags **VERIFY** with `--help`. | [ZecHub guide](https://zechub.wiki/guides/zcash-devtool) |
| **zingolib / zingo-cli** | Light-client wallet library + CLI. Default server is mainnet; custom server via `--server`. Testnet flags **VERIFY**. | [zingolib](https://github.com/zingolabs/zingolib) |
| **WebZjs + MetaMask Snap** | ChainSafe: Rust → WASM browser wallet library; Snap adds shielded send/receive in MetaMask, audited by Hacken. Spending key stays in the Snap; viewing key in page. Sapling confirmed, Orchard support reports conflict (**VERIFY**). | [ChainSafe blog](https://blog.chainsafe.io/zcash-in-the-browser-bringing-shielded-zec-to-metamask/), [GitHub](https://github.com/ChainSafe/WebZjs), [ZecHub](https://zechub.wiki/using-zcash/metamask-snap) |
| **Testnet faucet** | Valar Group faucet: 0.125 TAZ per IP / 24h; accepts unified, Sapling, transparent testnet addresses. URL **VERIFY**. | Chainstack Zcash tooling docs |

## Standards used

- **ZIP-321 Payment Request URIs** — `zcash:<addr>?amount=…&memo=<base64url>&message=…`. Wallets construct the transaction from a link or QR. Addresses should be checked against the intended network. [zips.z.cash/zip-0321](https://zips.z.cash/zip-0321)
- **ZIP-316 Unified Addresses** — Bech32m, HRP `u` / `utest`, no 90-char limit.
- **ZIP-173** — Sapling addresses, Bech32, HRP `zs` / `ztestsapling`.

## Decision for the MVP

| Option | Effort | Verdict |
|---|---|---|
| A. ZIP-321 URI + QR to an operator-controlled **testnet** address, operator-attested confirmation | ~0.5 day | **Implemented** (`TestnetManualAdapter`) |
| B. Automated confirmation: backend scans compact blocks from `testnet.zec.rocks` with the operator's UFVK (via zcash-devtool or a Rust sidecar using `zcash_client_backend`) | 2–4 days incl. Windows Rust toolchain | **Next step** — adapter seam ready |
| C. In-browser wallet via WebZjs / MetaMask Snap | 3–5 days, Snap UX + WASM build | Roadmap |
| D. zcashd RPC | — | **Rejected** (halted) |

Why A first: it is real Zcash (a real ZIP-321 request that any compatible wallet can pay with real shielded testnet funds), requires zero key handling on the server, and runs on Windows without a Rust toolchain. The honest limitation is confirmation, which the UI labels "operator-attested".

### Live-path blocker on this machine
No Zcash wallet tooling is installed (no Rust toolchain, `zcash-devtool`, `zingo-cli`). To enable option A:
1. Install a testnet-capable wallet (e.g. build `zcash-devtool`) and create a **testnet** wallet.
2. Put its Unified or Sapling testnet address in `backend/.env` as `VEILCARE_TESTNET_RECEIVE_ADDRESS`. The backend validates checksum + network and refuses mainnet.
3. Set `VEILCARE_OPERATOR_TOKEN`. When a payment with memo `VEILCARE testnet ref <REF>` arrives, confirm it:
   `POST /api/operator/donations/{id}/confirm` with `Authorization: Bearer <token>` and `{"txid": "<64 hex>"}`.

## Viewing keys and disclosure limits
- A **UFVK / incoming viewing key** lets the holder see incoming notes (amount, memo) to their addresses — suitable for an organization to prove receipts to an auditor without exposing spend authority. It reveals all incoming history for that key, so share narrowly.
- **Payment disclosure** for individual shielded transactions (ZIP-311) is not something we rely on; treat as **VERIFY**.
- Shielded transactions hide sender, receiver and amount on-chain; a txid alone proves only that a transaction exists.

## Security considerations
- Never accept seed phrases or spending keys — the server holds neither; the wallet signs locally.
- Validate address network before generating requests (done).
- Memo is encrypted to the recipient; it carries only a random reference.
- Testnet coins (TAZ) have no value; mainnet is disabled in code until an organization authorizes a receiving address.
