# KLD-007E Slice 3 — Fence-aware restore and admission rehearsal

## Existing behavior and scope

The backup command uses SQLite's backup API to take a consistent standalone snapshot. Verification runs SQLite integrity and foreign-key checks and returns a SHA-256 and record counts. Ordinary restore checks the supplied hash, copies to a staged file, deletes all sessions and pending account links, revokes unaccepted and unrevoked staff invitations, appends one restore audit event per revocation, and publishes a fresh file without overwriting an existing destination. Credentials and existing grants retain their established behavior. Slice 3 extracts that sanitation routine for reuse. The public restore API and its policy are unchanged.

All fence-aware work lives under tests. The rehearsal owns a temporary root and three fixed paths for a backup, an authoritative frozen snapshot and a disposable destination. Privileged SQL runs against an owned staged copy only. There is no application admission setting, network route, standalone executable, operational restore path or schema migration.

## Fence evidence and sanitation

The versioned fixture manifest records the synthetic epoch, recognized migration sequence, SQLite runtime version, and exact SQLite schema inventory including table, trigger and index definitions. Its hash binds that inventory. The expected inventory is supplied by trusted test code after fixture fence installation. The verifier also regenerates the expected INSERT, UPDATE and DELETE trigger definitions independently of manifest input. It rejects missing or replaced definitions and unreviewed tables. Known v1, v2 and v3 sequences are recognized. The full security and recovery fixture is v3. v1 and v2 also have direct restore smoke tests.

Triggers check a connection-local capability function. A missing function or a return value other than the expected value denies DML. An environment flag, API header, application mode change or foreign-key setting cannot register the function. The name is public. Code with file, schema or function-registration authority can circumvent this interlock. Old transactions that already hold the writer lock can finish before a fence is installed. SQLite version and trusted-schema handling are checked with a runtime probe. A production implementation would need a separately reviewed security model for these runtime settings and enforcement of writer permissions at the host.

The restore connection registers the fixture capability only after the backup hash, schema, fence and reconciliation checks pass. A SQLite authorizer permits the exact sanitation mutations to sessions, account links, the staff revocation column and invitation audit inserts and denies other DML and schema changes. The same sanitation SQL used by ordinary restore runs inside one immediate transaction. The connection then closes. A separate immutable reader compares each preserved table against the backup and verifies the expected session, link, invitation and audit changes. It checks mappings, integer-kobo totals, recovery stage, whole-row evidence, and committed gated UUID associations. The original backup and frozen comparison file remain read-only.

## Admission predicates

| Predicate | Synthetic enforcement |
| --- | --- |
| Approved artifact identity | Exact fixture release label required. This is a test label. A supplied string supplies no authentication of an executable artifact. |
| Known schema and epoch | Exact recognized migration sequence, epoch and schema inventory, checked again by the admitted connection factory. |
| Complete fence and supported runtime | Exact generated trigger definitions for the expected tables, runtime match and a live missing-capability denial / registered-capability acceptance probe. |
| Tenant readiness | Independent readiness check before sanitation and before publication. |
| Verified security cleanup | Exact expected changes and audit events; every other row remains identical. |
| Financial and recovery agreement | Frozen-source comparison, immutable rows and integer-kobo metrics, gated evidence linked to its committed record. Sending/conflict states block admission. |
| Explicit approval | Exact backup hash, frozen snapshot hash, manifest hash and fixture revision, approved with a labeled synthetic decision. |
| Safe publication and connection | Private staging, SQLite verification, fsync and atomic no-clobber publication. Writer capability issued only after publication for the exact verified disposable file. User-level authorization remains in force. |

The backup checksum establishes byte identity with expected evidence. Operational trust would require authenticated backup provenance and a separately signed, reviewed manifest and release artifact, plus independent approval and durable audit. The prototype's generated evidence and test labels carry no operational authority.

## Failures, rollback and quarantine

An expense committed after backup appears in the frozen-source comparison as a missing transaction ID, business scope and reference. The rehearsal returns a redacted reconciliation-required outcome, publishes no destination and issues no writer capability. An unresolved recovery conflict likewise blocks admission even when the two snapshots agree. No financial effect is replayed. A restored backup represents only the records captured by that backup.

The rehearsal rejects corrupt and wrong-checksum backups, modified manifests or triggers, unsupported or partial schemas and destinations outside the fixture. Faults at each sanitation statement, during staging, during financial or recovery reconciliation and immediately before publication leave the source snapshots and any existing destination unchanged. The staging cleanup runs on exceptions. A process kill can leave an unpublished private staging file, so an operational design must quarantine and clean orphaned artifacts without treating them as admitted files.

A pre-fence backup can be restored by the existing utility into an isolated quarantine. The fenced admission path rejects it. Before any future migration from quarantine, disconnect all writers, verify security and version state, reconcile post-backup effects, apply separately approved mappings as needed, install an approved fence, and rerun sanitation and admission checks. This promotion procedure is documented and remains unexecuted.

| Writer scenario | Evidence |
| --- | --- |
| Admitted mapped fixture adapter | Fresh owner login and complete mapped provisioning succeed. A revoked staff branch grant remains denied after fresh login. |
| Compatibility and direct SQLite writers | Old-style login and raw recovery writes fail. The raw connection also fails with an incorrect function value or foreign keys disabled. |
| Queued pre-fence registration, legacy recovery and application-mode change | Deterministic Slice 2 regression covers the waiting writer across fence commit, queued recovery and mode changes. |
| Unadmitted, damaged, unknown or pre-fence database | The harness issues no writer capability. Partially fenced files therefore stay in private quarantine. Missing triggers may permit unprivileged DML if a host exposes such a file. |
| Historical executable and fleet rollback | Historical source previously inspected. Actual older binaries, host permissions, startup admission, worker drain, and the production scheduler remain untested. |

Before an operational rollback, keep an authorized write freeze and quarantine the current source. Inventory and drain web services, background tasks and open SQLite handles. Keep trusted storage and a separate least-privilege restoration identity. Compare transaction IDs, scoped references, balances, recovery UUIDs and audits against a fresh frozen snapshot before any host switch. Admit only independently verified artifacts after a supervised run and approved incident disposition. Returning an unfenced file to an old process can reopen unsafe writes.

## Reproduce the evidence

Run `python -m unittest tests.test_fence_restore_admission tests.test_atomic_provisioning tests.test_pilot_database -v` from the repository root. The [redacted synthetic evidence](KLD-007E-synthetic-restore-admission-evidence.json) records hashes and counts, the exact-kobo projection, and the missing transaction ID and scoped synthetic reference. It omits SQL payloads, email addresses, link tokens, session values and financial descriptions.

## Readiness and next slice

D01 remains open for approved real ownership and mapping reconciliation. D04 remains open for independently verified artifact identity, host-level file controls, fleet admission and a mixed-version drainage drill. D05 remains open for an operational fenced restore tool, authenticated backup provenance, durable evidence and a timed host restore with frozen-source reconciliation. This work supplies synthetic evidence only. The next slice should specify the deployment trust and incident model, including signed evidence, isolated restoration identity and a host drill plan for separate approval.

Staff financial routing, mapped-only activation, deployment, billing and real trader onboarding remain NO-GO. Compatibility remains the default.
