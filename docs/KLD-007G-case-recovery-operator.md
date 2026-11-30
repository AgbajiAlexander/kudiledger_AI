# KLD-007G Slice 1 — Case-scoped recovery operator authorization

## Existing boundary and threat model

The application helper verify_gated_attempt_snapshot in app/api/branch_writes.py accepts an existing read transaction, organization, branch and attempt UUID. It checks the verified recovery row, gated organization marker, scoped transaction ID, reference and payload agreement. It returns the committed transaction ID and status to its trusted caller. Fence-aware restoration and existing unit tests call it directly. It verifies financial evidence but does not authenticate an operator, enforce a case, or audit access.

The separate legacy operator service requires current legacy owner membership and a recovery-operator grant. Its list and decision operations, and legacy acknowledgement and cleanup, exclude gated or malformed evidence. Changing a legacy grant, acting as an owner, manager, cashier or accountant, or possessing an application session supplies no credential in the synthetic case authority.

| Threat | Synthetic control |
| --- | --- |
| Impersonation, reused customer session or legacy administrator | High-entropy disposable operator bearer, stored as a digest, independently provisioned role and current status. |
| Self-approval or fabricated reviewer | Canonical Ed25519 approval against a provisioned reviewer identity and key. Reviewer and operator IDs differ and the reviewer must be active. |
| Cross-tenant, cross-branch and UUID probing | Derive the only query scope from the case. Optional assertions can only narrow by exact equality. Uniform denials, no listing and no arbitrary query endpoint. |
| Revocation or elapsed expiry during an investigation | Check current operator, reviewer, case and expiry at reservation, before the snapshot copy, before entering the verifier and before disclosure. |
| Snapshot substitution, attached database or writable SQL | Pin fixture file identity and signed digest. Read a verified private copy through immutable SQLite with an allowlist. Check original identity and digest again before disclosure. |
| Financial payload disclosure or duplicate effect | Return only a compact outcome. The adapter has no financial write, replay, release, acknowledgement or archival action. |
| Missing or modified access history | Reserve audit before reads, commit completion before disclosure and verify the append chain before each append. |

## Identity, case and approval

The trusted fixture controls enrollment. The synthetic operator credential is separate from app login and never stored raw. The independently named reviewer has a disposable Ed25519 signing key and a separately provisioned verification key. The controls database stores current statuses, cases and audit records across adapter restarts. The case states are requested, approved, closed and revoked. Expiry is computed from current time at each check and produces a denial. Scope is immutable and approval IDs are unique. A closed, revoked or expired case needs a new case and independently signed approval. There is no reopening operation. Multiple exact reads may occur in a live approved case, and each one has its own audit request ID. Re-applying a signed approval is rejected.

The version-one canonical JSON envelope has claims and signature. The Ed25519 message is the ASCII domain string KudiLedger synthetic recovery case v1, one NUL byte and canonical claims. The only authority label is synthetic-recovery-case-review. Strict ASCII serialization uses sorted keys and compact separators. The parser rejects duplicate and unknown fields, noncanonical input, unsupported version or algorithm and malformed identifiers. The signed fields are case UUID, operator UUID, reviewer UUID, unique approval UUID, case format version, authority, algorithm, issue and expiry timestamps and exact scope. Scope binds organization UUID, branch UUID, attempt UUID, snapshot SHA-256 and verify_gated_commit. The window is at most 15 minutes with five seconds of allowable future clock skew. A digest of the full validated approval envelope is stored in the access audit. No deployment-admission key or custody decision establishes recovery investigation authority.

## Read and disclosure sequence

1. In a SQLite writer transaction on the controls database, authenticate the operator and recheck the case and independently signed approval. Commit a reservation event before any snapshot access.
2. Recheck current authority, then copy the fixture-owned standalone backup into a new private directory. Require an exact filesystem identity match with the requested case and verify the approved hash on the copied bytes. Check the source file handle identity and reject non-standalone input.
3. Recheck current authority before querying the private copy. Run integrity and foreign-key checks, require a recognized schema and verify branch ownership by the approved organization. Use an immutable read-only SQLite connection and an authorizer that permits only the fixed read tables and read transaction boundaries. Direct DML, DDL, ATTACH, writable pragmas, commit and unrelated account reads fail.
4. Call the existing helper for the approved scope. Verify that the private copy remained intact. Recheck original identity and digest to detect replacement after the initial fingerprint.
5. In the final controls transaction, recheck authorization and append the outcome before returning any result. A revocation committed before that final transaction wins. Authority at the last committed access decision is the disclosure boundary. A revocation after that point can occur before an application receives the already-authorized result.

The response has only case_id, classification, committed_match, snapshot_sha256, verified_at and audit_id. Classifications are committed_match, inconsistent, and unresolved_or_missing. Unresolved and missing are deliberately combined. The adapter does not return transaction IDs, recovery UUIDs, personal data, descriptions, payloads, scope lists or ledger rows. Other denials use the same outward error. Internal audit classifications distinguish the failure.

SQLite file integrity, the controls database and result delivery are separate effects. An interrupted call can leave an unreconciled reservation. The harness returns no result until completion commits. It does not mark a reservation as successful after restart. A copy created before a concurrent revocation can be read by the private process only; the subsequent authorization checks prevent disclosure if revocation wins. The snapshot checks depend on trusted ownership of the fixture directory and SQLite files. A privileged process with independent filesystem or code access remains outside this boundary.

## Access audit

The versioned controls database uses unique case, approval and event IDs, immutable case scope, guarded lifecycle changes and an append-only access audit. Each access event binds sequence, event UUID, request UUID, case UUID, verified operator where available, verified approver and approval evidence digest where available, scope commitment, snapshot fingerprint, allowed operation, decision, outcome and timestamp. Canonical hashes link every event to its predecessor. The controls connection uses synchronous FULL and BEGIN IMMEDIATE. Unknown credentials and malformed approvals are classified without storing supplied tokens or rejected signed payloads.

Successful verification, identity and approval denial, revoked or closed cases, scope mismatch, expired approval, bad snapshots and unauthorized SQL are tested. Audit failure before reservation blocks the read. Audit failure at completion blocks disclosure and preserves the earlier reservation. An ordinary fault after a reservation supplies no implied success. SQL guards and the chain detect tested mutation, but a file owner could replace both history and its head. A production system needs independently trusted audit custody, preferably external anchoring, restricted access and independently approved response and retention procedures. UUIDs and hashes can still be sensitive metadata. Retention and legal holds remain pending.

## Evidence and remaining gates

Run python -m unittest tests.test_case_recovery_investigation tests.test_recovery_operator tests.test_financial_activation_rehearsal tests.test_branch_reads tests.test_branch_writes -v. The suite uses existing synthetic multi-organization and multi-branch restore fixtures, including sales, repayments, expenses, corrections, a gated UUID, unresolved legacy evidence and operator and staff audits. It rechecks an exact **7,498 kobo** balance, exact snapshot and source hashes, and continued denial of the revoked initiating staff grant. The [redacted evidence](KLD-007G-synthetic-case-investigation-evidence.json) records audit and authorization results. Faults and races use controlled injection and barriers. Independent human review, production identity and key provisioning, independent case approval, and operational custody remain future work.

All eleven blockers remain open. D03 now has a working synthetic boundary. D02 archival, D04/D05 deployment and rollback, D07 staff visibility, and D09–D11 operational, human and product-owner gates remain pending. Next, review independently controlled operator enrollment, revocation and access-audit anchoring, with D02 retention and late-retry design in its own slice.

Compatibility remains the default. Staff financial activation and real trader onboarding remain NO-GO. DigitalOcean remains paused and billing remains disabled.
