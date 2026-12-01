# KLD-008B Slice 9 | Independent recovery exercise

## Purpose and boundary

The rehearsal exercises retention, restoration, quorum loss, and historical verification with disposable synthetic evidence. It reuses the Slice 8 registry, archive, custody, root-epoch, and approval rules. The independently retained receipt signs the exact acknowledged archive, audit, witness, registry, custody, active epoch, incident phase, and eligible approver commitments. A source signature authorizes source evidence, an archive acceptance acknowledges it, and a separately provisioned retainer signs and preserves the accepted head.

| Authority | Responsibility |
|---|---|
| Administrator A, source and custody | Maintains synthetic source inputs and custody evidence. Receives public archive and approver keys for bootstrap. |
| Administrator B, archive | Owns archive storage, the archive signing key, and restoration audit. Receives signed public evidence. |
| Administrator C, observer and independent verifier | Independently verifies and retains current archive, witness, and audit commitments. Retains its own key and has no source, archive, or registry-root private credential. The offline verifier needs public inputs only. |
| Registry custodian | Owns the active root's credential. Uses the externally acknowledged epoch and the existing guarded registry ceremony. |
| Three recovery approvers | Independently control their own credentials. Two distinct, currently eligible identities must approve the same transition. |

The new local tests run under a shared Windows account. Ubuntu runs the existing distinct-UID permission drill separately. A local UID pass supports `VERIFIED_LOCAL_OS` for the tested permissions. The test host can still have a common unrestricted administrator. True cross-host administration is **NOT VERIFIED**. A shared account, writable volume, administrator, hypervisor or cloud management plane can invalidate the claimed boundary.

## Run the local exercise

```text
python -m tests.run_independent_recovery report --output recovery-report.json
python -m unittest tests.test_conversation_independent_recovery tests.test_conversation_multi_admin_recovery
```

Use a fresh report output path per exercise. The generated canonical JSON is deterministic for the captured inputs and uses a new exercise and domain for each disposable run. It includes the Git SHA, worktree state, versions, environment, responsibilities, assumptions, initial and final commitments, scenario decisions, byte-integrity results, and signed evidence references. No report option asserts verified cross-host enforcement. Retain report and anchor digests separately if they are needed for independent review. Embedded public evidence permits cryptographic checks and conveys no external trust by itself.

Example scenario fragment from a local report:

```json
{"scenario":"one_approver","expected":"RECOVERY_QUORUM_UNAVAILABLE","observed":"RECOVERY_QUORUM_UNAVAILABLE","authorization":"BLOCKED","classification":"VERIFIED_CRYPTOGRAPHIC","ledger_bytes_unchanged":true}
```

The final focused suite passed 89 tests in 438.083 s. The full Windows suite passed 438 in 803.101 s, including staging HTTPS and browser checks at 390 and 1440 px. Dependency, tracked-file, JavaScript and Git diff checks passed. See the exact-head CI run for Ubuntu permission results. The report exercises temporary unavailability, authentic restoration, stale or corrupt backups, missing independent current pin, an older root-epoch backup, unavailable quorum, incomplete activation, and historical verification. The regression suite additionally exercises mixed and truncated backups, disabled approvers, externally pinned epoch-audit prefixes, conflicting attempts, and real subprocess exits. A committed retention receipt can be exported again after response loss with its original predecessor. A file output failure does not undo an already committed SQLite record. Determine the accepted head before retrying.

## Optional three-host exercise

Use disposable private sandboxes with distinct administrators, separate administrator recovery channels, and no shared writable key storage. Each operator needs Python, the pinned project dependencies and OpenSSL. Administrator B needs write access only to the archive and restoration audit. Administrator C needs its own independently administered retention store and verified read-only evidence. Approvers generate separate Ed25519 credentials on their own machines and authenticate the three DER public keys and role UUIDs independently. Keep the private files local with owner-only access. Never transfer a signing key or raw financial database in the exercise packet.

1. **Bootstrap and verify the transfer.** B provisions its archive key. A uses the Slice 7 `prepare` command with B's authenticated archive public key and three `--approver ID PUBLIC_DER` arguments naming the independently provisioned approval identities. B runs the existing `receive` command against the separately authenticated bootstrap digest and sends the signed archive plus public anchor to C. C verifies the redacted package with `tests.verify_conversation_evidence`, using the separately authenticated anchor digest. The `prepare` command makes a one-shot transport fixture. For the complete supervised ceremony, start with a persistent synthetic source and custody fixture and a separately configured `RootCeremony` and `Observer` on the designated authorities. Keep those fixtures available throughout. Do not try to reconstruct their state or credentials from the transport files.
2. **Retain and acknowledge.** C authenticates its own retainer public-key fingerprint and maintains the latest accepted retention digest in independent storage. Transfer the exact archive head and the resulting retention receipt to the incident commander. If acknowledgment is interrupted, inspect the local retained record and retry the same input and predecessor. For subsequent retention supply the previously acknowledged receipt digest as `--expected`, never a caller's untrusted claim of latest state. The initial empty-store predecessor is 64 zero characters, written as `ZERO` in the command examples.

```text
python -m tests.run_independent_recovery retain --archive archive.json --anchor anchor.json --anchor-sha256 PIN --store retention.sqlite --retainer-public owner.der --retainer-sha256 OWNER_PIN --identity OWNER_UUID --expected ZERO --own-signing-key owner.pem --output receipt.json
```

3. **Withhold and stage the archive.** B takes the original disposable archive offline and preserves it. C confirms the current external pin survives, then checks the candidate and live read-only continuity using Slice 8 `prepare_restoration(ceremony, candidate, policy, current_archive_pin, incident_id)`. The observer signs the exact candidate bytes and trusted context. B records the approval using the command below. Archive loss plus loss of the external pin requires a frozen decision. Test a verified older archive against the newer independent pin before staging the authentic backup.

```text
python -m tests.run_independent_recovery record-restoration --archive archive.json --anchor anchor.json --anchor-sha256 PIN --candidate staged.sqlite --approval approval.json --audit-store restoration.sqlite --expected ZERO --own-signing-key archive.pem --output restored.json
```

4. **Authenticate restoration.** C repeats `retain` with `--restoration-audit restoration.sqlite --audit-head AUDIT_HEAD` using the independently confirmed audit digest and previous retention pin. C verifies the staged copy with the command below. The live supervised `RestorationAudit.admit` additionally rechecks source continuity. Select the validated archive explicitly after those checks. The portable check never installs a backup.

```text
python -m tests.run_independent_recovery check-restoration --archive archive.json --anchor anchor.json --anchor-sha256 PIN --candidate staged.sqlite --approval approval.json --audit-store restoration.sqlite --retainer-public owner.der --retainer-sha256 OWNER_PIN --retainer-identity OWNER_UUID --retention receipt.json --retention-sha256 RETENTION_PIN
```

5. **Exercise lost quorum before recovery.** The authorized observer constructs the incident declaration with `RootCeremony.declaration` after validating the retained context. B accepts it and C independently pins the new head. Generate a claim with `request-root --replacement-public replacement.der --output claim.json`, using the common archive and anchor flags. Approvers each run `approve-root --claim claim.json --identity APPROVER_ID --own-signing-key OWN_KEY --output approval.json`. Run `verify-quorum --claim claim.json` with no approvals, with one, and with the same approval twice. Each must return `RECOVERY_QUORUM_UNAVAILABLE` with a nonzero exit. After receiving two distinct matching approvals, pass each with its own `--approval` option. The CLI validates quorum. The existing `RootCeremony.approve` and `activate` still govern acceptance, proof of replacement-key possession and epoch activation. Never use a signed claim from a closed incident or older pinned head.
6. **Resume under supervision.** The registry custodian exercises the new root only after the activation receipt was independently acknowledged. The observer retains a fresh checkpoint before permitting current verification. C checks historical evidence with the original policy and the explicit historical mode. A separately retained audit pin must match the active-epoch incident audit. Compare the synthetic ledger hash before and after. Retain signed receipts and record host/principal identifiers and negative access evidence separately.
7. **Teardown.** Each operator accounts for its own disposable keys, staged copies and artifacts. Preserve approved redacted reports and independently retained audit commitments. Retire the fixture identities and remove disposable private material and copies under each host's own policy. Do not upload private keys, live credentials or raw source records.

## Escalation and signoff

The incident commander coordinates the freeze and requests declaration from the authorized continuity observer. The root/registry custodian prepares the replacement and performs activation only after independently retained approval. The independent approvers authorize the exact claim. The archive administrator preserves and acknowledges accepted records. The witness administrator verifies source and current pin continuity. A separate security reviewer checks the record, negative permission results and financial integrity. The product owner grants the manual return-to-service decision after that technical review.

With fewer than two eligible approvers, stop activation and preserve the existing incident and signed evidence. Keep the freeze during an outage. A timeout and the root administrator confer no approval authority. If quorum is permanently unavailable, require a separately designed and approved governance procedure before changing any current trust authority. Historical evidence may still be verifiable when trustworthy continuity survives.

No operational activation, deployment or real onboarding is approved. D01-D11 remain open. The next milestone should execute the independent-host drill with authorized operators, retain separately verifiable administration and signoff evidence, and review permanent quorum-loss governance.
