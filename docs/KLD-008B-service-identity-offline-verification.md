# KLD-008B Slice 5 | Service identity and offline evidence

## Identity and lifecycle

The offline protocol uses separate Ed25519 identities for producer, custodian, freshness witness, case-grant/export authority and reviewer. The verifier has public trust anchors and no signing key. Each operation is checked against its permitted role, stable identity and role-bound key fingerprint. The root registry and separate recovery approver have distinct key pairs. Service processes receive public registry handles and their own signing handle. Disposable tests run under one OS account and model separation through credentials, interfaces and process inputs. They provide no OS-level file isolation.

The root signs a versioned, append-only SQLite journal. Each change signs the preceding commitment and exact next registry sequence. Enrollment activates a new key at the committed sequence. A planned rotation ends the old key's authority at the same boundary and retains its prior public key. Revocation distinguishes compromise from removal of identity authorization. Expiry uses a registry sequence and advances through signed changes or a signed tick. There is no wall-clock key expiry in this fixture. Role changes, reused public keys or key IDs, and stale or competing changes fail closed. Live witnesses and exporters hold a consistent registry read snapshot while writing their own evidence journals.

A lost producer, custodian or witness key can be replaced through a root event with a signature from a separate recovery approver over the exact proposed transition and predecessor. A revoked credential cannot authorize its own restoration. Removal of identity authorization blocks this recovery path. A missing or inconsistent registry, unavailable root or unauthenticated recovery approval requires escalation. The fixture never rewrites the root, rolls back a registry or reopens a financial attempt.

## Accepted checkpoint and portable evidence

Slice 4 custody supplies the signed source proposal, coordinated backup observation, accepted receipt and disclosure attestation. The managed producer and custodian each sign the exact custody claim in the current registry view. The separate managed witness validates both signatures and the Slice 4 receipt, then appends its own signed commitment to the prior witnessed head. The managed enrollment layer gates portable evidence. Slice 4's original fixture keys continue to verify its source observations. Rotation of managed service keys leaves those original source signatures intact.

An older key can verify a historical operation only within its recorded activation and retirement boundary. In offline verification, historical authority relies on the externally pinned witness head, its signature chain and a current independently pinned registry. A claimed signing time from a potentially revoked service key cannot establish history. If the offline policy lacks the independent witnessed head, a cryptographic match leaves freshness and historical timing indeterminate.

The v1 package is bounded canonical ASCII JSON. It contains only versioned public registry history, signed checkpoint and managed-witness lineage, source commitments, the redacted manifest, signed case and reviewer statements, handoff and acknowledgement commitments, and a signed export commitment. Snapshot digests and retained history commitments bind the evidence. The package has no snapshots, bearer tokens, private keys, names, amounts, references or original financial IDs. Duplicate keys, unknown schema fields and oversized input are rejected. The verifier opens only the two files explicitly supplied on the command line and never follows an embedded filename.

## Export and offline use

The synthetic exporter rechecks the current Slice 4 custody head, independent managed witness and registry, and the live handoff's case grant, reviewer and branch read permission. It requires an existing exact acknowledgement plus a signature by that reviewer over the audit commitments. Acknowledgement records receipt. Agreement with an investigative decision still follows the separate investigation workflow. V1 permits only redacted cases. A reveal-enabled case can use the existing supervised workflow, but cannot export through this fixture. The same verified request persists one package in the export journal. Revoked reviewers cannot export again. Previously released packages cannot be remotely recalled.

Distribute the trust policy and its SHA-256 pin through independent authenticated channels. The policy pins the root and recovery public keys, legacy observation keys, expected source tuple, role identities, case and grant, registry head and latest witness. An independently trusted policy is a statement about a known checkpoint and authority view. It cannot establish present-day freshness when checked offline without updated policy.

```powershell
python -m tests.verify_conversation_evidence package.json --trust trusted-policy.json --trust-sha256 <independently-provided-digest>
```

The verifier imports no live application code and opens no ledger or identity database. It checks the registry and key boundaries, source bindings, coordinated pairing proof, witnessed acceptance lineage, disclosure policy, reviewer acknowledgement and export signature. It reports integrity, authorization, continuity and freshness separately. A successful result authenticates the investigator's report. Financial effect verification remains the original investigator's responsibility because the package contains no ledger rows.

## Evidence and production gap

Run `python -m unittest tests.test_conversation_offline_evidence` for lifecycle, tampering, crash and portable verification tests. Registry and export interruption tests use real subprocess exits and SQLite reopen. A separate CLI process verifies the package. Successful and failed exports are checked against the unchanged financial database bytes. The final focused run passed 62 tests in 198.434 s. The full Windows suite passed 411 tests in 645.530 s, including staging HTTPS, printing and reset revocation at 390 and 1440 px. Dependency audit, tracked-file, JavaScript syntax and Git diff checks passed. See the review PR for the exact-head GitHub result. No operational identity service, migration or route is introduced.

Production requires independently administered service accounts and security boundaries, a read-only backup producer, scoped reviewer credentials, hardware-backed or managed custodian keys, an independently operated witness and root policy distribution. Define emergency revocation and recovery approval and practise disaster recovery with separate control of backups and keys. Set retention and legal hold with audited access, bound verification capacity and monitor trust-head lag, rejected signatures and anomalous exports. All D01-D11 blockers remain open.

The next slice should rehearse separately administered sandbox identities and out-of-band trust distribution, including a real key recovery and revocation drill under those boundaries. Operational activation and real trader onboarding remain NO-GO.
