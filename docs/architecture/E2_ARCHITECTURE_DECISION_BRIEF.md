# E2 architecture decision brief

Status: **for decision**. Nothing in this brief is implemented or approved. It summarises the
eleven open questions (Q1–Q11) in `E2_DATABASE_PERSISTENCE_DESIGN.md` (committed in `35ab2be`) and
gives a recommendation for each. No code, configuration, schema, dependency or database was changed
to prepare it.

How to read each entry:

* **Fact**: established by reading the code or the committed documents at `35ab2be` (harness at
  `ef970c4`); the source is named.
* **Recommendation**: what this brief proposes; needs your decision.
* **Assumption**: believed but not verified; says what would confirm it.

---

## 1. Summary

| # | Decision | Recommendation | Blocks |
|---|---|---|---|
| Q10 | Migration tool | **Alembic**, exact versions pinned | **E2.1** |
| Q11 | Supported databases | **SQLite only** for E2; keep SQL portable, claim nothing for PostgreSQL | **E2.1** |
| Q3 | Claim lifetime | **Permanent claim history**, never released automatically; no `UNIQUE(intent_id)` | E2.3 |
| Q4 | Operator accept without output identity | **Not allowed** on the wallet-verified path; acceptance needs an identity that is claimed atomically | E2.3 |
| Q5 | Cross-path txid conflict; legacy audit txids | **Review** on conflict; **omit** txid from future public audit detail (separate change) | E2.3 (first half); separate change (second half) |
| Q1 | Donor sees own txid | **No**, not through VEILCARE's API | E4 |
| Q2 | Donor view when confirmed → review | A **distinct "payment received, under review" message**, never "awaiting payment" | E4 (projection consistent in E2.2) |
| Q6 | `created_height` safety margin | **Yes, 10 blocks**, calibrated in E5 | E3/E4 (creation path) |
| Q7 | Second chain-tip source | **Accept the single source for the testnet demo**; require a second source before any real-funds use | E5 / before mainnet |
| Q8 | Retention periods | Design values, with **non-applied attempts shortened to 90 days** | Before any deletion job (E2.5 or later) |
| Q9 | Public totals delay/rounding | **Daily batch publication**, no rounding on testnet | E4 |

Only Q10 and Q11 must be answered before E2.1. Answering Q3, Q4 and Q5 before E2.2 starts is
advisable, because they shape the tables E2.2 and E2.3 create.

---

## 2. Decisions that block E2.1

### Q10. Alembic or a custom migration runner

**Decision.** Which mechanism owns schema changes from now on, and whether a new dependency
(`alembic`, which pulls in `Mako`) may be added.

**Facts.**
* The schema is created only by `Base.metadata.create_all` at startup (`app/main.py`), which never
  alters existing tables; there is no version table and `PRAGMA user_version` is 0 on the demo
  database (design §2.2).
* Neither Alembic nor any other migration library is installed (verified in E2-A).
* SQLite cannot add a `UNIQUE` column or a `CHECK` to an existing table with `ALTER TABLE`; E2.4
  needs a `CHECK` on `donation_intents` (design §4.6, §7.2).
* Under Python 3.15's legacy `sqlite3` transaction control, DDL is not transactional unless `BEGIN`
  is emitted explicitly (design §2.1, §5.1).

**Options (design §3).** (a) Alembic; (b) explicit versioned SQL files; (c) a custom runner of
about 150 lines.

**Recommendation: (a) Alembic**, with pinned exact versions and hashes, hand-written revisions
only, `render_as_batch=True`, one transaction per revision, a baseline revision equal to today's
schema, and startup that refuses a database not at the expected revision.

**Justification.**
* *Technical*: migrations are the one code path that can destroy data. Alembic's batch mode handles
  SQLite's table-copy requirement, and it provides downgrades, a revision graph and schema
  comparison (`compare_metadata`) to prove the models and migrations agree. A custom runner would
  need all of that written and tested by us.
* *Security*: a new dependency is supply-chain surface. Mitigated by pinning versions and hashes,
  using it only at the command line (never at web request time), and not letting the web process run
  migrations automatically.

**Consequences.**
* E2.1 adds the dependency, `alembic.ini`, `migrations/`, an `adopt-baseline` command and migration
  tests; the existing demo database must be adopted explicitly after a backup.
* If you decline, E2.1 builds the §3.4 runner instead and gains its own unit tests; the rest of the
  plan is unchanged.

### Q11. SQLite only, or SQLite and PostgreSQL

**Decision.** Whether E2 targets SQLite only, or must also be built and tested for PostgreSQL.

**Facts.**
* `.env.example` mentions a `postgresql+psycopg://` URL, but no PostgreSQL driver is installed and
  no test has ever run against PostgreSQL (design §2.2).
* The demo deployment is a single machine with SQLite (2B-1D design §8).
* Several E2 mechanisms differ by engine: `BEGIN IMMEDIATE` (SQLite) versus advisory locks
  (PostgreSQL); partial indexes and `NULLS DISTINCT` happen to agree (design §4.6, §5.1, §7.3).

**Options.** (a) SQLite only, documented as such; (b) both, with a PostgreSQL test run in CI.

**Recommendation: (a) SQLite only for E2.** Write migrations and SQL in a portable style where it
costs nothing, but do not claim PostgreSQL support and do not ship PostgreSQL-specific code paths.
The `.env.example` line should say PostgreSQL is untested (a one-line change inside E2.1, if
approved).

**Justification.**
* *Technical*: the PostgreSQL-specific parts (advisory locks, a test server) would be built without
  a deployment that needs them, and untested database code is worse than none.
* *Security*: claiming support we have not tested invites an untested production configuration;
  concurrency guarantees (§7 races) were designed and would be tested on SQLite only.

**Consequences.** E2.1's event hooks are SQLite-only; the E2.5 PostgreSQL run is dropped. Moving to
PostgreSQL later becomes its own phase with its own concurrency tests.

---

## 3. Decisions to make before E2.2 / E2.3 (advisable now)

### Q3. Permanent claim history, or one claim per intent

**Decision.** Whether an output identity `(txid, output_pool, output_index)`, once claimed by an
intent, can ever become claimable again, and whether an intent may hold more than one claim.

**Facts.**
* E1 never releases claims, and an intent can hold more than one (for example after an operator
  accepts a different identity following review) (`store.py`, `service.py::resolve_review`; design
  §2.4).
* Claims survive `confirmed → review` and an operator's decline (E1 comment in
  `resolve_review`).

**Options (design §4.6).** (a) Permanent claim history: the identity is the primary key, rows are
never deleted, no `UNIQUE(intent_id)`; (b) one claim per intent for life with `UNIQUE(intent_id)`,
which an operator must explicitly release before a different identity can be accepted.

**Recommendation: (a) permanent history.** Release, if ever needed, should be a later, explicit,
audited operator action, not something E2 builds.

**Justification.**
* *Technical*: it matches E1, so the 126 E1 service tests apply unchanged; the primary key alone
  enforces "never double-counted", with no nullable-column caveats.
* *Security*: an output that once counted for one donation can never silently count for another,
  even after a reorg or a declined review. Only adding rows, never removing them, also keeps the
  history auditable.

**Consequences.** A genuinely mistaken claim blocks that output until a release workflow exists;
that is fail-closed. E2.3 tests: claims survive review and decline; a second intent can never claim
the same identity.

### Q4. Operator acceptance without an output identity

**Decision.** Whether an operator may move a wallet-verified intent from `review` to `confirmed`
when no output identity is known (for example, review reached from `pending_payment_missing` with
nothing seen since).

**Facts.**
* E1 allows it: `resolve_review(accept=True)` with `seen_identity = None` confirms without any claim
  (design §2.4). It behaves like the legacy operator attestation.
* Without a claim, nothing in the database prevents the same transaction being counted for two
  intents.

**Options.** (a) Allow, as E1 does; (b) forbid; (c) allow only with an identity the operator
supplies, which is then claimed atomically like a verifier claim.

**Recommendation: (c), which forbids identity-less acceptance (b) in effect.** Acceptance on the
wallet-verified path requires an identity: either the one the verifier saw, or one the operator
enters (txid, pool, index), inserted into the claims table in the same transaction. If an operator
cannot name an output, the donation can be declined, or handled outside this mode.

**Justification.**
* *Technical*: every confirmed wallet-verified donation then has a database-enforced claim, so
  double counting is impossible.
* *Security / auditability*: the operator's action is tied to a specific output, recorded in the
  audit event (as a code, not the txid publicly) and the internal attempt history. Operator
  authority stays, but every exercise of it leaves an exact trace.

**Consequences.** This **changes an E1 rule** (`service.py::resolve_review`), which needs your
approval. No existing E1 test exercises identity-less acceptance: every review test in
`test_verification_service.py` reaches review with an identity (`overpaid_needs_review`). So no
existing test changes. E2.3 adds tests that refuse acceptance without an identity and that claim an
operator-supplied identity atomically. The operator API (E4) gains the optional identity fields.

### Q5. Cross-path txid conflicts, and txids in legacy audit events

**Decision (two parts).** (i) What happens when the verifier finds, for a wallet-verified intent,
a transaction an operator already attested on a legacy `testnet_manual` intent; (ii) whether future
legacy audit events stop publishing txids.

**Facts.**
* Legacy attestations store only a txid, no output identity, so they cannot enter the claims table
  (design §4.6).
* `donation.testnet_confirmed` events put `txid=…` in public audit detail, readable through
  `GET /api/audit/events`. The hash chain covers that text, so existing events cannot be edited
  without breaking the chain (design §8.2).

**Options.** (i) review (proposed), confirm anyway, or reject. (ii) keep txids; replace them with a
keyed hash (design §8.2); or omit them.

**Recommendations.**
* (i) **Review**, with reason `txid_operator_attested_elsewhere`, checked against
  `donation_intents.txid` in the same transaction as the claim.
* (ii) **Omit** the txid from future public audit detail. The txid remains in
  `donation_intents.txid`, which is not public once Q1's API change is made. This deviates from the
  design's "keyed hash" suggestion: a keyed hash adds a secret to manage, and the public gains
  nothing from it. A keyed hash is only worth it if a public cross-reference is wanted later.

**Justification.**
* *Technical*: (i) a conflict across paths means two payment records for one transaction; a human
  must decide.
* *Privacy*: (ii) a public txid linked to a donation id lets anyone look the transaction up on
  chain. Existing events stay as they are and the documentation says so.

**Consequences.** (i) belongs in E2.3 with a regression test. (ii) is a separate, approved change to
`routers/donations.py` and should land **before any real testnet donation is confirmed**. Its test
asserts that no new audit detail contains a 64-hex string.

---

## 4. Decisions that can be deferred

### Q1. Should a donor see their own txid

**Decision.** Whether VEILCARE's API shows a wallet-verified donor the transaction id of their own
payment.

**Facts.**
* Legacy: `GET /api/donations/intents/{id}` is unauthenticated and returns `txid`.
  `POST /api/receipts/verify` returns it to the receipt-token holder. The frontend shows a shortened
  txid on `Donate.tsx` and `Transparency.tsx` (design §2.3).
* The donor's own wallet already records the txid.
* The receipt token is a bearer secret: anyone it is shared with or leaked to sees what it shows.

**Options.** (a) Never through VEILCARE (design default); (b) on the receipt-token path only.

**Recommendation: (a) never through VEILCARE's API** for the wallet-verified path. Separately, stop
returning `txid` from the unauthenticated `get_intent` for legacy intents, in the same separate
change as Q5 (ii).

**Justification.**
* *Privacy*: the txid is the strongest link between a donation and the chain. The donor already has
  it in their wallet, so showing it adds no information for them, only exposure if the receipt
  token travels.
* *Security*: nothing in VEILCARE's flows needs it from the browser.

**Consequences.** E4 tests assert that no wallet-verified response contains a txid or any
64-hex string. The legacy API change alters the frontend display (`Donate.tsx` would stop showing
it). That is user-visible and needs its own approval.

### Q2. What the donor sees when a confirmed donation goes to review

**Decision.** The donor-facing wording and status for a wallet-verified donation in `review`,
especially after it was `confirmed`, for example after a reorg.

**Facts.**
* The legacy status union has three values (`awaiting_payment | confirmed | expired`), in the
  backend and in frontend `types.ts`.
* The design's legacy projection maps `review` to `awaiting_payment`, which removes a disputed
  payment from `confirmed` aggregates (design §5.9).

**Options.** (a) Show the legacy projection (`awaiting_payment`); (b) an additive donor-facing state,
"payment received, under review", alongside an unchanged legacy `status`.

**Recommendation: (b).** Keep the projection for aggregates, but never tell a donor whose payment
was seen that it is "awaiting payment".

**Justification.**
* *Security / financial safety*: "awaiting payment" invites the donor to pay again, which is a real
  loss of donor funds. "Received, under review; do not pay again" avoids that.
* *Honesty*: reorgs and disputes are real; the state should say so without technical detail.

**Consequences.** E2.2 only has to keep the projection consistent and atomic. E4 adds the additive
field, on the receipt-token path only, and the copy. Tests check that no path shows
`awaiting_payment` wording for an intent whose identity has been seen.

### Q6. Safety margin on `created_height`

**Decision.** Whether to record `created_height` slightly below the observed tip.

**Facts (harness `verifier/ironwood_verifier.py`).**
* A payment mined below `created_height` is `rejected` with `mined_before_intent_created`, which
  goes to review.
* An intent whose `created_height` is above the server's current tip is an `error`
  (`intent_created_above_server_tip`).
* The memo binds a payment to an intent through a random 12-hex-character reference (48 bits,
  `secrets.token_hex(6)`, `routers/donations.py`).

**Options.** (a) No margin; (b) subtract a fixed margin (the design suggests 10 blocks).

**Recommendation: (b), 10 blocks.**

**Justification.**
* *Technical*: a tip observed slightly ahead of the wallet's view (or a fast donor) would otherwise
  send a genuine payment to review or produce an error.
* *Security*: a lower bound that is 10 blocks lower does not let a stranger's payment match. Matching
  still requires the exact memo with an unguessable reference generated at creation time.

**Consequences.** One configuration value (`created_height_margin`), validated against
`max_reorg_depth`. Tests check that heights never go below 1 and that the margin is applied exactly
once. **Assumption**: 10 blocks is enough; calibrate in E5 with real timing data.

### Q7. A second, independent chain-tip source

**Decision.** Whether the testnet demo may rely on one lightwalletd server for tip observations, or
must compare against a second source.

**Facts.**
* The wallet syncs from one server, and the tip comes from the same server (2B-1D threat M4; design
  §6.3).
* VEILCARE does not verify headers or proof of work. The staleness and drop checks catch faults,
  not an attacker controlling that server.

**Options.** (a) Accept the single source for the testnet demo; (b) require a second source before
E5.

**Recommendation: (a) for the testnet demo.** A second, independent source (or header
verification) is a hard requirement before any mainnet or real-funds use. The UI and documents
must never say "independently verified".

**Justification.**
* *Technical*: testnet has no real value at stake; a second source adds network access, a new
  dependency and configuration for no testnet benefit.
* *Security*: the limitation is real, so it is stated, not hidden.

**Consequences.** Copy review in E4 checks the wording. Tip observations record `source_id`, so a
second source can be added later without changing the schema.

### Q8. Retention periods

**Decision.** How long verification attempts, idempotency keys and tip observations are kept.

**Facts.**
* Attempts hold txid, output identity, heights and timestamps, but no keys, paths or memos (design
  §4.4).
* Audit events cannot be deleted without breaking the hash chain (design §8.3).

**Options (design §8.3).** Attempts: delete non-applied rows 180 days after the intent is terminal
and keep applied rows; claims kept for life; idempotency keys 30 days; unreferenced tip observations
7 days.

**Recommendation.** The design values, except **non-applied attempts deleted after 90 days**.
Applied attempts and claims are kept, because they explain every state change and prevent double
counting.

**Justification.**
* *Privacy (data minimisation)*: non-applied attempts are diagnostic noise that still contains
  txids; 90 days covers incident investigation for a testnet demo.
* *Auditability*: everything that changed state is kept.

**Consequences.** No deletion job exists until E2.5 or later. When one is built, it logs counts,
not contents, and tests prove that applied rows and claims are never deleted.

### Q9. Delay or rounding for public wallet-verified totals

**Decision.** Whether public per-campaign wallet-verified totals update in real time.

**Facts.**
* Current progress aggregates update on every confirmation and read only the `testnet_manual` and
  `simulated` modes. A wallet-verified mode is ignored today (design §2.3).
* A total that changes by exactly one donation, timed against public block times, can link a
  donation to a block.

**Options.** (a) Real time; (b) delayed batch; (c) rounding; (d) both.

**Recommendation: (b), publish wallet-verified totals as a daily batch**, with no rounding on
testnet.

**Justification.**
* *Privacy*: a daily batch breaks the timing link for all but the quietest campaigns.
* *Accountability*: totals stay exact, so organisations are still accountable.
* Rounding can be added for mainnet if campaigns are small.

**Consequences.** An E4 decision with its own tests; nothing in E2 depends on it.

---

## 5. Cross-cutting notes

* **Operator authority.** Operators keep the final say on `review` (accept or decline), always with
  a version check, an idempotency key and an audit event. Q4 narrows acceptance to an identified
  output. Operator actions never publish a txid (Q5 ii).
* **Facts this brief relies on that were re-checked for it.**
  * HEAD is `35ab2be`.
  * The verifier's `created_height` checks (`intent_created_above_server_tip`,
    `mined_before_intent_created`).
  * The reference is generated with `secrets.token_hex(6)`.

  Everything else is cited from the committed design document.
* **Assumptions still open.**
  * The demo database has no foreign-key violations (checked in E2.1).
  * The races in design §7 reproduce under forced interleaving (proved in E2.4).
  * 10 blocks is an adequate `created_height` margin (E5).
  * Alembic's batch mode behaves as documented on SQLite 3.53 (E2.1 tests).

---

## 6. What answering this brief unblocks

* Q10 and Q11 answered → E2.1 can be specified and approved.
* Q3, Q4 and Q5 (i) answered → the E2.2 and E2.3 table definitions and test lists are final.
* Q5 (ii) and Q1 (the legacy API part) → a separate privacy change, recommended before any real
  testnet donation is confirmed.
* Q2, Q6, Q7, Q8 and Q9 → recorded now, implemented in E2.5, E3, E4 or E5.
