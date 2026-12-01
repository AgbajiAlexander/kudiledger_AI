# KLD-008B Slice 8 | Multi-administrator archive recovery

## Trust and administrative boundaries

| Domain | Authority in the rehearsal |
|---|---|
| Host A, source owner | Retains source proposals and the synthetic financial bytes. It can supply signed commitments. |
| Host B, archive and custody administrator | Retains accepted archive records and restoration audit decisions. Archive keys are separate from custody credentials and cannot approve root replacement. |
| Host C, observer, witness and verifier | Validates live continuity, independently retains current heads, and can approve an exact staged backup for restoration. The offline verifier has only public keys. |
| Registry administrator | Writes authorized registry events and incident audit records in the active root epoch. |
| Three distinct recovery approvers | Two eligible pinned identities must authorize a root transition or disable a compromised peer. One approver conveys no quorum authority. |

Protocol tests verify signing roles and independent expected heads. The Ubuntu drill runs distinct unprivileged UIDs for the three approvers, archive and other established roles, exercising foreign credential reads, journal writes, and database writes. Windows runs portable protocol and process tests. Native Windows UID enforcement and independently administered cross-host enforcement are **NOT VERIFIED**. A shared unrestricted administrator, hypervisor, cloud management account or backup administrator can defeat a supposed host boundary.

## Archive restoration

1. Freeze current trust operations if the archive is lost, unavailable or inconsistent. Collect the pinned domain, archive identity, latest archive head, latest restoration-audit head and witnessed source evidence through separately authenticated channels.
2. Stage the candidate as a standalone SQLite backup. Validate its schema, append-only triggers, SQLite integrity and exact signed predecessor chain under the original pinned archive identity. Require its final digest to match the surviving external head. Independently reconcile the registry, custody, witness and incident audit against that head and confirm the active root epoch. Verify epoch-bound service audit entries using the pinned staged archive when the live archive is unavailable.
3. The observer signs approval for the exact restoration incident, staged backup bytes, trusted and candidate heads, source tuple, archive identity, registry, witness, custody and audit commitments, and root epoch. An invalid candidate is rejected before a successful decision can be written.
4. The archive administrator appends a signed VALIDATED decision to the separate restoration audit. This record binds the predecessor, decision sequence, incident, approval and timestamp. Preserve the resulting audit pin independently. An identical retry returns the already committed decision. A conflicting retry aborts.
5. Recheck the staged bytes and both independent pins at admission. A separately authorized administrator explicitly selects the validated candidate. The rehearsal never overwrites an unavailable store or reconstructs missing authoritative history from the producer.

Missing, out-of-date, partially restored, mixed, corrupt, or modified backups fail closed. Losing both witness and archive evidence blocks recovery. With no externally trusted latest head, availability of well-signed old history leaves current continuity unverified.

## Quorum and epoch audit

Root replacement continues to require two of three distinct pinned recovery identities. Using the same signed approval twice, presenting an unknown identity, replaying an approval for an older head or different root/domain, and presenting an approval from a disabled identity all fail closed. With zero or one eligible approver, keep root replacement and current operations frozen. No timeout or registry-admin override changes the threshold. Escalate to the product owner and independently administered recovery authority, preserve the signed incident evidence, and apply a separately reviewed offline recovery policy before any further activation.

Disabling a compromised approver itself requires signatures from the other two eligible identities. The resulting archive advance invalidates pending approval and requires a fresh claim. This slice does not re-enroll or replace an approver. Sequence and predecessor commitments govern ordering. Clock skew and delayed messages convey no authority to sign against an older head.

New incident-audit records are version 2 and sign the active root epoch, exact external checkpoint, prior audit head, registry/witness heads and existing incident fields. Each step requires an acknowledged archive checkpoint for the preceding audit state. Revocation and recovery keep registry changes and their audit records in the same SQLite transaction. Existing version 1 audit bytes and signatures remain verifiable through the authenticated epoch cutoff. Later records under the old root are rejected. A service incident left open across a proposed root transition stays frozen. The fixture requires explicit completion under its original authorized epoch before it will declare a root transition. An independently pinned audit cutoff detects stale or truncated service history.

The end-to-end rehearsal withholds the live archive, admits an exact staged copy, blocks an unavailable quorum, activates an approved replacement root and requires a fresh archived checkpoint before resuming current verification. Historical redacted evidence remains explicitly verifiable under its original root. The offline verifier cannot infer present-day freshness from an old pin or verify ledger settlement from a signed investigator report.

## Optional independently administered drill

Use three disposable hosts with distinct administrators and separately controlled recovery approvers. Follow the Slice 7 off-host transfer commands for source observation, archive acceptance, and offline checking. Generate each host's keys on that host. Transfer only public keys, signed observations and commitments. Distribute anchor digests and current witness/archive/restoration-audit pins separately. Retain an independent backup of each required head outside any shared administrative account.

On Host B, withhold the archive. On Host C, authenticate a staged archive with the surviving pins and prepare the signed restoration approval. Host B records the decision in its separate restoration audit and receives the independently confirmed audit head before selecting the backup. Test an older signed backup against the newer external pin. Repeat with fewer than two approvers and confirm frozen state. Restore quorum, rehearse activation and verify earlier evidence offline. Record who independently controlled keys and pins, which access attempts were denied, and what infrastructure remains shared. Without that evidence, leave cross-host enforcement marked NOT VERIFIED.

## Evidence and next milestone

Run `python -m unittest tests.test_conversation_multi_admin_recovery` for staged restoration, quorum, concurrent acceptance and post-transition audit tests. Genuine subprocess exits cover before and after restoration audit commits and post-epoch declaration, revocation, approval, and recovery. The inherited root tests exercise approval and activation exits and unavailable external acknowledgement. The synthetic financial database stays byte-for-byte unchanged throughout every new rehearsal. The final focused suite passed 84 tests in 560.244 s. The full Windows suite passed 433 in 952.392 s, including staging HTTPS and browser checks at 390 and 1440 px. Dependency, tracked-file, JavaScript and Git diff checks passed. See the exact-head release workflow for Ubuntu UID evidence.

The next milestone should run the manual drill on separately administered hosts and agree the operational process for loss of multiple approvers, retained audit pins and backup custody. Production activation and real trader onboarding remain NO-GO. D01-D11 remain open.
