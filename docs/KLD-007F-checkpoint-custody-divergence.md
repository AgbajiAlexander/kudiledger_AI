# KLD-007F Slice 2 — Independent checkpoint custody and divergence recovery

## Scope

This rehearsal uses disposable SQLite databases, a separate fixture-controlled custody authority, an external latest-witness projection and disposable Ed25519 credentials. It extends the existing signed admission and fenced restore harnesses. All new authority and inspection code is under tests. No runtime settings, routes, background jobs, hosting or financial migrations are introduced.

## Threat and trust model

| Threat | Tested or modeled control |
| --- | --- |
| Old journal or substituted journal identity | Pinned identity, exact custody head equality and full local event-chain verification. Compare the retained prefix with independently witnessed receipts. |
| Old or truncated custody history | Compare the signed receipt chain with a separately retained latest witness. An internally valid historical chain can still be stale. |
| Checkpoint modification, wrong key or fake advancement | Verify strict canonical Ed25519 receipts against a separately supplied public key. Bind the exact previous receipt and journal head. Authenticate advancement requests with a fixture requester credential. |
| Conflicting concurrent writes | Serialize custody acceptance with SQLite BEGIN IMMEDIATE. Require exact prior head and strictly advancing sequence before durable append. |
| Replay after interruption or fresh registry | Record case, approval and operation commitments at acceptance. The signed target binds the enrolled journal ID and custody public-key fingerprint. |
| Compromised executor or custodian | An enrolled requester can propose valid-shaped batches, and a compromised key can sign false claims. Separate controls must verify source evidence, artifacts, approvers, credentials and incident decisions. |
| Lost, altered or possibly published restore | Preserve original evidence, compare manifests and frozen financial state, quarantine an uncertain target and keep restore and writer authority unavailable. |

The logical custodian owns an isolated fixture directory and signing key. The executor requests an advance; the supported interface supplies no replacement, rewind or deletion operation. A separate directory holds the latest witness. Subprocess tests demonstrate independent connections and contention on the same custody data. The tests share a local operating-system account and do not enforce independent physical or host privileges.

## Signed receipt and enrollment

A receipt is a canonical JSON envelope containing a statement and its lowercase-hex Ed25519 signature. The signed message is the domain string KudiLedger synthetic custody checkpoint v1, one NUL byte and the canonical statement. Canonical encoding uses ASCII, sorted keys and compact separators. The verifier rejects duplicate or unknown fields, noncanonical encoding, unsupported versions and algorithm, wrong journal, invalid signature, and wrong or revoked key.

The statement binds format and evidence versions; registered journal and authority identities; signing key identifier and algorithm; issued time and unique batch ID; accepted sequence and event head; prior sequence and event head; previous signed receipt digest; case, approval, operation and immutable case-evidence commitments; and last accepted lifecycle state. The synthetic trust object pins the registered journal ID and verification public key and supplies key status. Issuance time is monotonic within the accepted fixture history and supplies no trusted external time. Expiry and revocation of the underlying admission approval remain enforced by the existing admission verifier.

Enrollment is performed once for a fixture. The signed admission target encodes the registered journal UUID and the custody public-key fingerprint, in addition to fixture-owned path checks. The old approval cannot be transferred to another journal or authority by starting with an empty local database. The custodian also rejects separately proposed batches that reuse any previously consumed case, approval or operation commitment. Retain accepted commitments even when local journal changes never commit. HMAC-SHA256 binds the fixture requester to the complete advancement request. It is an executor-to-custodian credential and supplies no Ed25519 signing capability.

## Advancement and cross-file ordering

1. The executor verifies the admission evidence and live source bindings, locks the journal with BEGIN IMMEDIATE and checks the local head against custody.
2. The executor computes the new suffix inside its local transaction and authenticates a request binding the exact prior head, proposed head, case metadata and appended events.
3. The custodian locks its receipt database, verifies the witness, all signed history, the request credential, the suffix hashes and legal state progression. A reservation advances two events together. Later transitions advance one. Retained identity commitments and independent SQLite uniqueness prevent duplicate accepted heads.
4. The custodian signs and appends the receipt. It writes and flushes the proposed latest witness and atomically replaces the witness file, then commits the custody transaction. Success is reported only after commit.
5. The original journal transaction commits. Only then can the existing synthetic restore proceed. Publication and admission remain separate journal decisions.

These effects do not share one atomic commit. A crash before custody acceptance can leave no consumption. A crash after witness replacement but before custody commits creates a custody-behind-witness discrepancy. A crash after custody acceptance but before journal commit leaves signed reservation commitments in custody. A crash after local commit but before acknowledgement leaves a consumed local decision and accepted receipt. No restart infers whether an external side effect succeeded or releases a writer. The prototype is fail closed under a mismatch and implements no repair or automatic replay.

## Read-only divergence classifications

| Category | Evidence supported | Recommended disposition |
| --- | --- | --- |
| CONSISTENT | Both authenticated heads match and no active or unknown decision was found. | Preserve evidence. Normal admission still requires a new authorized decision. |
| CHECKPOINT_AHEAD | Local head matches the immediately prior accepted receipt. | Freeze and quarantine. Preserve consumed identifiers. Investigate interruption and possible local rollback. |
| JOURNAL_AHEAD | Verified custody head appears as a matching prefix of the internally consistent local chain. | Freeze. Establish whether custody is current and whether local events have independently authorized acceptance. |
| JOURNAL_ROLLBACK | Local head matches an older, nonadjacent retained receipt. | Freeze and preserve historical copies. Determine why the projection is historical before considering correction. |
| CUSTODY_ROLLBACK | Signed history is internally valid but older than the separately observed latest witness. | Freeze. Recover verified custody evidence under independent control. This can also indicate an interrupted custody commit. |
| CONFLICTING_HISTORY | Head or identity mismatch outside a verified prefix, invalid signatures or independently unverified chain. | Freeze and escalate as an integrity incident. |
| MISSING_EVIDENCE | Required journal, custody or latest-witness evidence is unavailable. | Freeze. Locate independently retained evidence. Preserve custody commitments that remain verifiable. |
| UNKNOWN_OUTCOME | Heads agree, but a consumed, restoring, published or indeterminate operation still lacks a terminal disposition. | Quarantine the case and establish the actual outcome. |

Categories describe observations. More than one cause can fit any observed gap. The investigator never reconnects a writer, publishes a file, restores a database, resolves legal ownership or edits a journal. It reports local and trusted custody heads, the latest common receipt, known consumed digests, unresolved operation commitments, integrity results and a disposition recommendation. Existing restore inspection continues to distinguish an observed target from recorded publication or writer admission. A target with an incorrect digest is conflicting evidence, and a matching file alone is insufficient to establish the outcome.

## Incident authorization and disposition

Preserve original files and hashes, suspend restoration and admission, quarantine possible targets and capture the independently retained witness and signed receipts. Identify affected commitments and uncertain cases, then obtain the exact signed admission evidence and compare the frozen source, exact-kobo transactions and scoped references, mapping and fence state, and gated recovery UUID associations. No status should be inferred from the presence of a restored file or a timeout.

| Operation | Future authorization |
| --- | --- |
| Read-only inspection and preservation | Case-scoped incident investigator with auditable read access. |
| Correct an untrusted local projection or accept a reconciled journal | Custody operator verifies signed history; independent human security reviewer and product owner approve an evidence-bound disposition. A separate recorder appends it. |
| Retry a failed or uncertain restoration | Preserve history. Require approved incident disposition, a fresh case and full signed approvals. Unknown financial outcomes must first be reconciled. |
| Admit a writer after reconciliation | Require all original admission predicates, current release and host evidence, plus a new approval. The authority to inspect or restore grants no writer capability. |
| Roll back an application or database | Keep the write freeze. Require custody, infrastructure, independent security and product approval for the exact rollback plan and frozen-source reconciliation. |

This is a documented authorization design. The slice supplies no correction, unfreeze, override or resume mechanism. In a future supervised host rehearsal the incident coordinator records approvals and verifies that no old worker can restart while the target is quarantined.

## Evidence custody and verification

The export contains the enrolled opaque journal identity, custody sequence range, verification-key fingerprint, canonical signed receipts and a latest-witness reference. The accompanying incident report has classifications, consumed commitments, unresolved operation commitments, integrity status and an empty incident-disposition reference for synthetic investigations. Verify receipts against an independently supplied public key and latest witness. An embedded witness alone provides no freshness. Retain trusted history and the witness outside the executor's rollback authority.

An operational custody service would require independent storage, separate identities and filesystem controls, protected signing and requester credentials, revocation and externally authenticated time, artifact provenance, persistence rehearsal, legal holds and independently approved procedures. This prototype supplies no proof of physical isolation, trusted production key custody, power-loss durability, coordinated-compromise resistance or approved host recovery. Identifiers and commitments are confidential metadata in real cases; SHA-256 does not encrypt identifiers. Keep raw financial and recovery evidence, personal data and credentials in restricted incident systems. Product, privacy and legal approval of retention and legal holds remains pending.

## Evidence and blocker status

Run python -m unittest tests.test_checkpoint_custody tests.test_durable_admission_journal tests.test_signed_admission tests.test_fence_restore_admission -v. [Redacted synthetic evidence](KLD-007F-synthetic-checkpoint-divergence-evidence.json) records signed receipt verification, conflicting checkpoint proposals, restart and partial-commit cases, read-only divergence and preservation of the 7,498-kobo balance and recovery records. The fault tests distinguish actual subprocess termination from injected storage and publication errors. The full regression suite retains post-backup financial effect denial, gated UUID checks, immutable financial rows, staff grant revocation and the unmounted staff financial routes.

All eleven activation blockers remain open. D04 still requires verified deployed artifact and fleet isolation and approved admission. D05 requires independently supervised host restoration, rollback, financial reconciliation and independently administered external custody. D09, D10 and D11 still require real infrastructure and physical-device evidence, independent human security review and explicit product-owner authorization. Next, independently review an incident-disposition record and production custody threat model, then request separate approval for a supervised synthetic host drill.

Staff financial activation and real trader onboarding remain NO-GO. Compatibility remains the default, DigitalOcean is paused, and billing is disabled.
