# KLD-007E Slice 1 — Synthetic v2/v3 mapping catch-up

D01 remains open. The reviewed baseline is de1350fc5a912e0b052a5f5172ddb6749d598ab0. No schema migration is required for this rehearsal. The only prospective writes are an organization, its default branch and a corresponding organization OWNER grant. The branch retains the existing business ID. A deterministic UUIDv5 in a separate namespace identifies the proposed organization. Existing mappings and branch assignments stay intact.

## Plan and approval

The planner opens an immutable SQLite backup, fingerprints its bytes and uses the existing tenant-readiness checks alongside SQLite integrity and foreign-key checks. It recognizes the complete v2 and v3 schemas. It reports correctly mapped, eligible, ambiguous, structurally invalid, and unsupported cases. A unique legacy OWNER backed by an existing user is evidence for proposing a synthetic mapping. For mapped branches the legacy and organization owner grants must agree through the default branch. Partial relationships, orphans, contradictions and identifier conflicts block execution. Neither names nor other personal attributes establish ownership.

The manifest lists proposed identifiers, evidence and conflicts, and binds them to the backup fingerprint, schema, matching source records and expected final mapping state. Identifiers in the checked-in example come from synthetic accounts. Any future operational review must handle manifests as restricted material because account and business identifiers are linkable. The example exposes no names, email addresses, credentials, transaction descriptions or recovery payloads.

An exact hash, explicit approval decision, authority and provenance are required. The only accepted authority today is the labeled test fixture. Any use with actual records would require independent ownership evidence and independently verifiable product-owner approval tied to the exact manifest, with restricted execution and durable audit evidence. The current rehearsal has no such authority.

## Execution and reconciliation

The test harness owns its temporary target and verified SQLite backup. It independently regenerates the manifest and opens only the owned target for writing. Under BEGIN IMMEDIATE it verifies the source and rechecks all ownership and integrity predicates before inserting the mappings. It checks the resulting state before committing. An exception rolls back the whole transaction. Replaying the exact verified final state is a no-op. A schema, ownership or other protected-record change makes the approval stale. A lock serializes concurrent executors.

Whole-row digests compare identity and every stored column of accounts, security artifacts, sales, repayments, expenses, adjustments, reversals, recovery and audit records along with business and customer relationships. The fixture independently checks the customer balance at 999 kobo and reruns tenant readiness against a fresh backup. The checked-in JSON records a synthetic manifest and approval, before/after checks, rejection, rollback and replay evidence. It is review evidence produced by tests and has no durable or independently authenticated audit guarantee. Repeat the rehearsal with python -m unittest tests.test_mapping_catchup -v from the repository root. For a failed synthetic rehearsal, keep the verified original snapshot, discard the temporary target, and rerun from a fresh fixture after investigation. A future operational restore requires a separately approved maintenance window, verified off-line backup and an explicit decision about subsequent ledger activity.

## Readiness decision

| Gate | Status |
| --- | --- |
| Synthetic v2/v3 catch-up | Verified by the focused rehearsal |
| Approval control suitable for operational use | NO-GO, test authority only |
| Real data reconciled | Pending authorized snapshot access and review |
| Historical ownership independently verified | Pending |
| All legacy writer paths compatible | Pending. Compatibility registration can create unmapped businesses after a successful catch-up |
| D01 closure | Open |

The next slice should verify atomic mapping creation for every writer intended to remain active at cutover, and establish evidence that older writers can no longer create unmapped rows. The subsequent operational review needs conflict disposition, verifiable approval, audited execution and fresh reconciliation. All other activation blockers remain open. Staff financial routes stay gated, compatibility stays the default, DigitalOcean stays paused, billing stays disabled and real trader onboarding stays NO-GO.
