# KLD-007D slice 4 activation assessment

**Staff financial activation is NO-GO.** Baseline `dfd2c525b0f4758138b780cbb0857fd5532d949a` passed its [post-merge release gate](https://github.com/AgbajiAlexander/kudiledger_AI/actions/runs/46376849264/job/141706871441). This assessment and the exception paths exercised below use disposable synthetic data. Neither financial router is mounted by the standard app. There is no runtime activation switch. DigitalOcean remains paused, billing disabled and real trader onboarding NO-GO.

## Evidence and limits

| Classification | Outcome |
| --- | --- |
| Implemented and directly tested | Mapping checks on v1, v2 and v3, unmapped compatibility writers, corrupt assignments and absent defaults, revocation and scope, recovery after suppressed acknowledgement, conflicting concurrent UUID use, malformed or missing evidence, owner/operator legacy separation and journal retention, and backup/restore with exact financial totals and staff audit validation. The existing synthetic suites also cover queued revocation, foreign objects, duplicate references and all twelve closed routes. |
| Inspected and partially exercised | Compatibility-mode provisioning can create unmapped businesses after v2/v3. Local simulation used the current compatibility writer. Historical binaries and a mixed-version live deployment were not run. |
| Documented, awaiting operational rehearsal | Quiesce all writers, preserve source and evidence, actual external restore and reconciling any post-snapshot effects before resuming. Physical devices, real infrastructure and external alert response remain open. |
| Not implemented | Approved v2/v3 mapping backfill, archived UUID lookup and replay control, managed operator authorization, customer-creation idempotency, staff UI response-loss journey and production routing. |

The [redacted rehearsal report](KLD-007D-synthetic-activation-evidence.json) records fixture and snapshot metrics. Generate again with the existing backup, restore and readiness utilities and `python -m unittest -v tests.test_financial_activation_rehearsal`. The fixture includes two organizations, three branches, staff assignments, legacy prepared and rejected attempts, gated committed attempts, all five financial record kinds and separate audit records. The post-backup expense is deliberately absent from restore. Its durable source and attempt must be reconciled before writes resume. A restore revokes previous sessions and pending staff links. A fresh authorized session can recover and exactly replay a backed-up UUID, while a revoked role remains denied after signing in again.

## Mapping and owner reconciliation

Use a verified quiesced snapshot and `python -m app.operations.tenant_readiness <snapshot>`. Nonzero issue counts or a partial/unsupported schema block activation. Scope checks include missing or duplicate maps, default counts, cross-organization and orphaned assignments, and missing effective owners or mismatched legacy and organization owner sets. An internally consistent but historically wrong mapping is undetectable from relational checks alone. Compare it against approved migration and provisioning history. Freeze the affected scope, obtain a verified backup and independent review, and have the product owner approve the exact correction and audit trail. Use a separate approved additive backfill for v2/v3. The v1 tool is unsuitable on those databases. Keep financial rows and references intact. [Ownership procedure](KLD-007B-legacy-migration.md#ownership-drift-and-approval)

## Recovery, operator authority and retention

The gated POST acquires an immediate writer transaction, rechecks the live actor and branch, and commits the record with its exact UUID association. Exact retries by that actor return its immutable transaction ID. Changed payloads conflict, and a new UUID with the same reference cannot produce another financial effect. Missing evidence is an unknown outcome. Corrupt or mismatched evidence yields a conflict rather than an invented success. Do not automatically retry on a missing attempt. Customer creation can duplicate even if the same UUID is submitted, as the test demonstrates.

Legacy list, acknowledgement cleanup and operator decisions now exclude tagged and malformed evidence, including tagged rows with an unexpectedly blocked stage. A missing or rewritten marker can still make corrupt data indistinguishable from genuine legacy evidence. The current journal lacks a database-enforced immutable gated format. Older handlers without marker checks could expose, prune or modify tagged evidence, so older writers and recovery workers cannot coexist with active staff writes.

`verify_gated_attempt_snapshot()` is a read helper with no route, independent operator identity, capability check, case approval or audit. Its caller can select organization, branch and UUID. A host reader with access to the database could enumerate identifiers and use the helper outside an approved case. For synthetic rehearsal only, the trusted local fixture supplies the scope. Before real use require a named authenticated operator, time- and case-bound approval of the exact organization, branch and attempt, verified read-only snapshot access, output minimization, and append-only access and result audit. Staff and branch managers have no implicit operator rights. A revoked actor's evidence remains available to an approved process, without reinstating permissions or posting another transaction.

Propose keeping gated committed records and replay UUIDs available through the approved retry and investigation window, whose duration remains open. Until approved and tested, disable any gated deletion or archival. An archive needs a durable UUID lookup or tombstone with scope, payload match information and committed record linkage, checked before writes. Test late retries after archive/restore and denial for changed payloads and revoked users. Keep unresolved and conflicting attempts under an evidence hold independent of routine verified legacy cleanup. Minimize retained descriptions, identifiers and raw payload after the requisite dispute period only when exact replay semantics remain provable. Legal/privacy retention and any integrity constraint changes need separate approval.

## Mixed-version and rollback boundaries

| Combination | Disposition |
| --- | --- |
| Current code, documented schema and compatibility | Existing owner writes remain supported. Compatibility registration can leave new businesses unmapped. Synthetic verification only for gated data. |
| Known v1/v2/v3 immutable snapshots | Scoped inspection is supported by the readiness tool. Use version-appropriate restore utilities. v1 backfill is v1-only. |
| Mapped-only | Keep inactive globally. Requires verified v2/v3 catch-up and atomic provisioning across every writer. |
| Older writer or recovery worker sharing activated data | Unsafe. Can create unmapped businesses, bypass live staff policy, or apply legacy cleanup to gated rows. Old restore tooling may also preserve pending staff links. |
| Unknown/partial schema or downgrade without a rehearsal | Unsupported. Freeze writes and escalate. |

For rollback, freeze traffic and background workers, inventory deployed binaries and queued/uncertain writes, save a verified current snapshot and recovery evidence, and select a compatible build and schema. Restore only to a separate target. Reconcile the frozen source against the snapshot before any switch, including exact-kobo totals, scoped references, attempt UUIDs and transactions committed after backup. Preserve immutable history and suspend ambiguous operations. Revoke stale sessions and pending links, verify mappings and owner authorization, rehearse restore, and obtain operator and explicit product-owner approval before resuming. A compatible forward fix is preferred once newer permissions have operative effect. Historical-binary rollback and actual infrastructure cutover remain NO-GO.

## Activation blockers

All entries are **Open**. CI success supplies synthetic evidence only.

| ID | Severity and subsystem | Gap and required remediation | Acceptance and evidence | Responsible role |
| --- | --- | --- | --- | --- |
| D01 | Critical, mappings | Synthetic v2/v3 catch-up and atomic provisioning are rehearsed. Operational ownership approval and mapping reconciliation remain pending. | Verified backups, no drift or missing mappings, and reviewed exact-kobo reconciliation. | Database and security |
| D02 | Critical, recovery retention | Synthetic copy-and-verify archival, late and conflicting retries and rollback uncertainty passed rehearsal. Retention duration, independent custody and human security acceptance remain pending. | Late retry, archive/restore, tamper and concurrent no-duplicate tests. | Product, privacy and ledger |
| D03 | Critical, operator trust | A synthetic case-scoped boundary and access audit passed rehearsal. Real identity, independent case approval, operational audit custody and human security review remain pending. | Authorized scoped verification after revocation; denial of enumeration and write attempts. | Security and operations |
| D04 | Critical, writer compatibility | The synthetic fence denied legacy writers. Fenced restore and writer admission are rehearsed on disposable fixtures. Synthetic signed custody, divergence inspection and durable single-use admission passed rehearsal. Authenticated deployed artifact identity, operational fence enforcement and writer fleet verification remain pending. | Mixed-version shutdown drill and recorded process inventory with denial tests. | Operations |
| D05 | Critical, rollback | The synthetic restore blocks missing post-backup effects and preserves the fence. Signed approval, publication tracking and journal rollback detection are rehearsed with logically separate local signed custody. Independently supervised host restoration and rollback with authenticated provenance remain pending. | Timed drill with no unexplained kobo, missing references or recovery states. | Database and operations |
| D06 | High, customer replay | Synthetic scoped idempotency, concurrent delivery and stale-restore denial passed rehearsal. Approved identity and field policy, API and messaging integration, durable cross-worker identity, verified restore continuity, physical-device tests and human approvals remain pending. | Concurrent/restart/lost-response tests without merged customer histories. | Product and ledger |
| D07 | High, staff visibility | Field and role visibility policy remains provisional. Approve minimal projections and role access. | Signed field policy and end-to-end denial matrix. | Product and security |
| D08 | High, interruption UX | HTTP rehearsal is synthetic. Implement verified recovery UI and no blind retries. | Observed interrupted, expired and revoked journeys on physical mobile devices. | Product and frontend |
| D09 | Critical, host and device | Public TLS, monitoring, off-host recovery and representative physical-device checks are pending. | Approved infrastructure and physical acceptance artifacts. | Operations and pilot supervisor |
| D10 | Critical, independent review | Independent human security approval is pending. | Recorded human decision on the exact activation revision. | Independent security reviewer |
| D11 | Critical, product approval | No operational activation authorization. | Explicit approval after every blocker above is closed. | Product owner |

See the [KLD-007E deployment trust and supervised host-drill plan](KLD-007E-deployment-trust.md). See also the [KLD-007F durable admission and synthetic custody rehearsal](KLD-007F-durable-admission-evidence.md). Before requesting a separately approved host drill, independently review authenticated external custody and the checkpoint-divergence protocol. Operator scope and retention remain separate follow-on reviews.

See the [KLD-007F checkpoint custody and divergence rehearsal](KLD-007F-checkpoint-custody-divergence.md). Independent operational custody and authorized incident disposition remain pending.

See the [KLD-007G synthetic case-scoped recovery investigation rehearsal](KLD-007G-case-recovery-operator.md). D03 remains open.

See the [KLD-007G durable replay and retention rehearsal](KLD-007G-durable-recovery-replay-retention.md). D02 remains open.

See the [KLD-007G customer creation idempotency rehearsal](KLD-007G-customer-creation-idempotency.md). D06 remains open.
