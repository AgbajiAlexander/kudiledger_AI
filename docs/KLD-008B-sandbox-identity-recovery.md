# KLD-008B Slice 6 | Sandbox identity and emergency trust recovery

## Three levels of isolation

The cryptographic tests use separately enrolled Slice 5 producer, custodian, witness, reviewer and case keys. Root and recovery keys have different public anchors. The distribution signer is also separately pinned. The portable process drill starts a worker with one administratively supplied key handle and public registry history. A request can name an operation and payload. It cannot select a key path, replace startup trust or claim another role. Windows workers share the host account, so this drill provides no filesystem isolation.

The Linux permission drill provisions temporary directories and starts seven processes with distinct unprivileged numeric UIDs and GIDs and no supplementary groups. Root in the protocol is one of those UIDs. OS root only creates the disposable fixture and drops child privileges. Keys and private working directories use mode 0600 and 0700 respectively. The synthetic ledger is root-owned and read-only. Each signer completes a real Ed25519 operation using its own handle. Processes attempt cross-role private-key reads, journal writes and SQLite ledger updates. The verifier has no private key. The drill checks exact financial database bytes and emits only counts and the result. No host accounts or network services are provisioned.

| Role | Permitted operation in the rehearsal | Enforced limit |
|---|---|---|
| Source producer | Propose and sign observed checkpoint evidence | Cannot sign acceptance or advance the managed witness |
| Checkpoint custodian | Sign checkpoint acceptance | Cannot mutate the read-only synthetic ledger |
| Freshness witness | Attest accepted history in its journal | Cannot write custody records or expose its private key to the reviewer |
| Registry root | Enroll, rotate and revoke in the append-only registry | Service-key recovery requires the independent approver |
| Recovery approver | Countersign the exact declared transition | Its key cannot issue a root registry event |
| Case reviewer | Use an active case grant and sign acknowledgement | Cannot sign custody or witness evidence |
| Offline verifier | Use public evidence and separate trust inputs | No private key or financial database access is required |

Run the standard Windows tests without elevated privileges. On an approved disposable Linux host with OpenSSL and UID/GID switching, run `sudo -n -- /usr/bin/python3 scripts/sandbox_identity_permissions.py`. Exit 77 and status NOT VERIFIED indicate unsupported local enforcement. The Ubuntu release workflow runs the Linux permission drill explicitly. A passing UID drill establishes local discretionary access controls for those processes. It does not establish separate host administration or protect against the fixture's OS root.

## Out-of-band distribution

Distribute the current anchor document and its SHA-256 pin through separately authenticated channels. The anchor pins the distributor public key, trust domain, root and recovery fingerprints, source tuple, custodian identity, stable-service commitment and current envelope head. The independently signed, domain-separated Ed25519 envelope carries the protocol version, domain, sequence, predecessor, registry and witness heads, same authority and source commitments, exact policy digest, issue time and validity limit. The verifier requires every predecessor and the separately pinned latest head. Policies embedded in evidence convey no trust. Unsupported versions, substituted roots, domain or source changes, role substitution and stale prefixes fail closed. Missing or expired freshness is indeterminate. Root rollover requires a separately approved ceremony and is outside this fixture.

The publisher checks root registry integrity, complete accepted custody, the managed witness head, and retained producer proposals before it appends. It holds the relevant SQLite read snapshots during publication. Registry and witness commitments must advance on known histories. Exact repeats of the same request return the accepted envelope. Conflicting publication requests for the same predecessor lose the race. Committed publication and external pin acknowledgement are separate. Validate the signed committed envelope before advancing the independent pin after interruption.

The CLI continues to accept an explicitly pinned Slice 5 policy. Slice 6 also supports an independently pinned distribution anchor.

```text
python -m tests.verify_conversation_evidence package.json --trust policy.json --trust-envelope chain.json --trust-anchor anchor.json --trust-anchor-sha256 PIN_FROM_SEPARATE_CHANNEL
```

The offline verifier has no live database or service dependency. Verification authenticates the investigator's report and establishes freshness relative to the separately distributed head and validity interval. It cannot prove a ledger effect or learn about an undistributed incident or revocation.

## Emergency runbook

1. Declare an incident for the exact affected identity and old key. The sandbox service policy freezes new managed witnessing, package export and trust publication while a declared incident is unresolved.
2. Compare the independently pinned root registry and witness heads with custody and retained source proposals. Missing, corrupt, stale or contradictory state stays blocked. Keep the original evidence.
3. Revoke the compromised key in the Slice 5 registry. The revocation and signed incident audit commit in one root database transaction. Current signing is denied even if a request claims an earlier signing time.
4. Have the separate recovery approver countersign both the incident-specific replacement bound to registry and witness heads and the existing Slice 5 registry recovery transition. A missing approver leaves the incident frozen.
5. Apply recovery under the same root SQLite writer boundary. The replacement gets a new fingerprint and activation sequence. Recovery and its audit commit together. Verify the resulting registry against the recorded head and advance the independent policy pin. Then publish and authenticate a new trust envelope.
6. Re-verify historical managed witness evidence and the redacted handoff, recheck authorization at export, and retain the audit. Never recreate source or ledger records, delete evidence or reopen an uncertain financial write.

Every audit step is append-only and root-signed, with a predecessor commitment, incident and identity, old and replacement key IDs, reason, approval evidence and approver fingerprint, registry before and after, witness commitment, timestamp and continuity result. Exact retries return the recorded step. Conflicting retries require investigation. Approval, revocation, recovery and publication drills exit the child process around SQLite commits. A registry commit without an updated trusted pin remains unavailable. Root registry and witness disagreements require independent intervention.

## Disaster recovery and next decision

The tests withhold custody, witness, producer and registry files independently, corrupt a registry and stage stale backups. A staged copy after process exit conveys no authority. Verify byte integrity, registry lineage, accepted custody and witnessed head against independently retained commitments before admission. The sandbox detects a stale copy when an independent newer pin survives. A coordinated rollback of every store and the externally trusted pins, compromise of all relevant signers, or an administrator who can subvert the entire host remains outside the model. Backups, trust pins, key custody and audit retention require genuinely separate control in a future environment.

Run `python -m unittest tests.test_conversation_sandbox_recovery` for portable trust distribution, process boundaries, compromise, backup and recovery checks. Existing Slice 5 regressions cover enrollment exits, queued operations, retired keys and malformed offline packages. The financial database remains byte-for-byte unchanged across successful and failed recovery drills. The final focused run passed 70 tests in 249.315 s. The full Windows run passed 419 tests in 573.889 s, including staging browser at 390 and 1440 px. Dependency audit, tracked-file, JavaScript and Git diff checks passed. See the exact-head GitHub Actions job for Linux enforcement evidence.

Next rehearse a separately administered sandbox with independently retained witness and audit pins, time synchronization, backup restoration and emergency trust-root change approval. Define responsibility, response times and retained evidence before operational use. D01-D11 remain open. Operational deployment and real trader onboarding remain NO-GO.
