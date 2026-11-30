# KLD-007F Slice 1 — Durable admission decisions and evidence custody

## Scope and data model

The implementation is in the synthetic test harness. The normal application, financial database, startup, recovery authority, default compatibility mode and route mounting continue to use the existing runtime wiring.

The disposable fixture explicitly initializes two SQLite files at schema version 1. The decision journal has a pinned identity, an insert-only case table and an append-only event table. Case, approval and operation UUIDs have independent uniqueness constraints. The immutable case record commits the canonical signed-envelope digest, trusted approval-set digest, operation, scope, target, backup and frozen-source fingerprints, artifact and fence fingerprints, revision, schema sequence, epoch, readiness, and financial and recovery reconciliation digests. The approval-set digest includes trusted public-key fingerprints and role bindings. No signed envelope or key material is persisted.

Events have an integer sequence, fixed state vocabulary, case foreign key, decision timestamp, redacted outcome class, optional publication fingerprint, previous digest and current digest. The same case cannot enter a state twice. The supported interface does not update or delete cases or history. Table guards reject updates and deletes. Full transition, publication, outcome and chain validation run inside the append transaction. A privileged database or host administrator can change the files or remove guards. Integrity relies on independently trusted custody evidence as well as application constraints.

## Atomic consumption and lifecycle

The existing Ed25519 and signed policy checks run before the private reservation call. Canonical evidence, keys and roles, policy, time, fixture paths, artifact bytes, backup and frozen snapshots, fence/runtime manifest, readiness and reconciliation evidence must match. The store does not supply any financial capability. No network route, CLI, startup migration, production worker or deployment setting exposes it.

| State | Predecessor | Durable evidence and next action |
| --- | --- | --- |
| PREPARED | None | Reserve all three UUIDs and bind exact evidence. PREPARED and CONSUMED share one transaction. |
| CONSUMED | PREPARED | Persist one-time use before privileged side effects. No remaining path to unused. |
| RESTORING | CONSUMED | Record before controlled staging and sanitation. |
| PUBLISHED | RESTORING | Require verified no-clobber publication and recheck the resulting target digest. Publication alone supplies no writer capability. |
| ADMITTED | PUBLISHED | Existing Slice 3 admission successfully issued the adapter. Append with the matching publication fingerprint before releasing that adapter to the caller. |
| FAILED | RESTORING or PUBLISHED | Confirmed restore rejection without publication, or confirmed admission rejection after verified publication. Approval stays consumed. |
| OUTCOME_UNKNOWN | RESTORING or PUBLISHED | Conflicting or indeterminate outcome requires investigation and quarantine. Approval stays consumed. A crash may leave the previous state as the last durable record. |

Terminal states have no transition out. A subsequent attempt needs a fresh approval after the prior outcome and destination have been independently investigated. A restart cannot reconstruct writer capability from a decision record. The available writer remains subject to the original user-level privileges.

Each mutation acquires BEGIN IMMEDIATE in the decision journal and then in the custody SQLite file. Both use rollback-journal mode and synchronous FULL. An independently supplied journal identity and an exact current checkpoint must match before writing. The custodian advances the checkpoint with compare-and-swap on the old identity, version, sequence and digest. The checkpoint commits first, while the journal still holds its writer transaction. Competing processes serialize on the journal writer lock. SQLite or checkpoint errors abort and are reported as redacted rejection classes.

The two files **do not share an atomic commit**. A crash after the checkpoint commit and before the journal commit makes the checkpoint ahead. The harness then blocks further consumption, inspection export and admission through that store. It cannot repair or roll back the checkpoint automatically. A committed decision with a failed or missing acknowledgement stays consumed. The power-loss durability of a specific host filesystem and storage device still needs qualification.

## Publication and read-only recovery inspection

The database restore, destination publication, operation journal and external custody are separate effects. The journal tracks verified outcomes, and the application never derives publication or admission solely from a destination appearing. A confirmed file with incomplete journal evidence is quarantined. When a stored publication checksum and the file disagree, or the file is missing, classify conflicting evidence. An admitted record with a changed file or lost capability conveys historical admission only. Even legitimate financial writes can change the file fingerprint; this inspection does not certify an active writer or authorize a new one.

The inspector verifies the anchored chain, owned backup and frozen identities, fence manifest and retained readiness/reconciliation projections through read-only connections. It distinguishes absent work, consumed before restore, interrupted restoration, a staged file awaiting investigation, possible publication, verified publication without admission, historical admission, confirmed failure, unknown outcome and conflicting evidence. An incomplete staging file is preserved for investigation. The inspector neither issues an adapter nor repeats a restore, posts a financial effect, promotes a staged file or cleans up forensic artifacts.

The synthetic subprocess tests terminate before verification, before consumption, during the SQLite transaction, after durable consumption, after the RESTORING event and between checkpoint and journal commit. Additional injected exceptions exercise the Slice 3 copy, sanitation, reconciliation and publication stages, plus failure after the destination is linked, before PUBLISHED is recorded, and after the adapter is constructed but before ADMITTED is durably recorded. These latter tests simulate interruption; they are not hard process-kill or storage-power-failure evidence. Concurrent child processes using the same files demonstrate one-time reservation and rejection after restart. Inspection stays read-only after failures.

## Integrity and independent custody

Each event hash covers version, pinned journal identity, immutable case binding, sequence, case reference, state, timestamp, outcome, publication digest and previous event digest. Verification traverses the entire chain, applies the transition rules and compares the head and event count to a current checkpoint delivered through separate custody. Missing, reordered or modified events fail verification. A fully rewritten chain can pass internal consistency with a rewritten checkpoint. The test independently preserves the original checkpoint and rejects that substitution. Rolling only the decision journal back to a valid older copy also fails, including an attempted approval replay.

The synthetic custody file is logically separate; the same local account can modify both files. It simulates independently trusted storage. A stale checkpoint fails when it is compared with the current journal; coordinated rollback or compromise of both files and the external pinned identity is beyond the prototype. An operational design needs an independently administered, authenticated monotonic service or externally signed latest checkpoint, durable replicated retention, controlled enrollment, separate incident reconciliation and strict access control. Live journal and custody files must never share backup rollback authority.

| Duty | Proposed operational control |
| --- | --- |
| Admission executor | Present signed evidence and request a scoped decision. Cannot erase history or publish checkpoints. |
| Journal recorder | Append legal events and store references. Cannot grant writer or human approval. |
| Checkpoint custodian | Independently owns the latest authenticated checkpoint, compare-and-swap authority and durable retention. |
| Verifier and approved reviewer | Read redacted exports and independently supplied checkpoints. Cannot change live decisions. |
| Incident investigator | Case-bound access to protected keys of reference, frozen evidence and failed targets. Cannot replay a decision or promote a file. |
| Retention administrator | Enforce approved access, retention and legal holds separately from application writers. |

The export contains an opaque journal ID, version, sequence range, case and operation IDs, digests, state/outcome classifications, chain head, checkpoint reference and verification result. It can be checked without the SQLite files using the separate trusted checkpoint. The checked-in synthetic report adds aggregate reconciliation evidence. A report's embedded checkpoint only aids correlation; treat it as untrusted until compared with the independent copy.

Case and target identifiers and digests are restricted metadata in real use. Hashing does not encrypt low-entropy or guessable fields. Financial descriptions, personal contact information, sessions, credentials, raw recovery payloads and signing keys are excluded. Where a case investigation needs scoped transaction identifiers or recovery UUIDs, retain them separately under case-specific access and redact them from ordinary exports. Product, legal and privacy approval of retention and legal holds remains pending.

## Results and next milestone

Run python -m unittest tests.test_durable_admission_journal tests.test_signed_admission tests.test_fence_restore_admission -v. [Redacted synthetic evidence](KLD-007F-synthetic-admission-evidence.json) includes an admitted case, stage classifications and rejected replay and rollback checks. These are synthetic cryptographic and SQLite results. The project still needs independently controlled checkpoint custody, recovery runbooks for checkpoint/journal divergence, trustworthy runtime and storage, real host and device evidence and recorded human decisions.

All eleven activation blockers remain open. D04 still needs approved fleet isolation and real deployment admission. D05 still needs independently supervised host restore, rollback and durable external evidence with financial reconciliation. D09, D10 and D11 require approved host and device evidence, independent human security review and explicit product-owner activation approval. The next slice should specify and independently review the external checkpoint custody and divergence protocol, including signed checkpoints and monotonic storage, before requesting a scoped host rehearsal.

Staff finance activation and real trader onboarding remain NO-GO. Compatibility is the default, DigitalOcean is paused and billing is disabled.
