# KLD-008B Slice 7 | Cross-host trust continuity and root recovery

## Trust domains

```text
Source and ledger ----> Custody ----> Managed freshness witness
        |                   |                    |
        +----------- public commitments --------+
                                                 v
Root registry ----> Continuity observer ----> External archive ----> Reviewer pin
                           ^                         |
          Two of three recovery approvers           +----> Offline verifier
```

| Domain | Authority and limit |
|---|---|
| Source producer and financial owner | Supplies signed source proposals. Its key cannot change witness or archive retention. |
| Custody and freshness witness | Authenticate accepted snapshot pairs and witnessed lineage under their existing separate keys. |
| Registry root | Signs registry events in its authorized epoch. It cannot sign the observer, archive, or recovery quorum proofs. |
| Three recovery approvers | Two distinct, independently pinned keys must approve a root transition. The approvers do not write the registry. |
| External observer and archive | The observer checks source, custody, witness and audit prefixes. The archive independently verifies the proof and retains it under a separate key. |
| Reviewer and offline verifier | Hold public evidence, a separately provisioned archive pin, and read-only verification capabilities. |

The fixtures use separate SQLite stores and signing handles. The archive subprocess receives the archive key and public evidence. The Ubuntu permission drill checks local UID and filesystem enforcement, including an archive-owned private directory. A shared runner administrator can still control all local identities. True independently administered hosts are **NOT VERIFIED** in the automated rehearsal.

## External archive and continuity

A versioned observer statement binds trust domain, source tuple, signing authority, sequence and previous archive commitment, request ID, operation, and UTC metadata. A checkpoint records the registry head and sequence, custody head, witnessed head and sequence, incident-audit head and sequence, and redacted policy commitment. Before signing, the observer checks the underlying stores and verifies that the previously retained commitments still appear as exact prefixes. The archive appends a separately signed acceptance binding that statement. Its hash becomes the next external pin. Before handing the head to a reviewer, retain it through an independent authenticated channel.

The archive validates every predecessor, enforces append-only rows and serializes competing appends. Exact retries return the existing record even if the producer missed acknowledgement. A missing archive, corrupt evidence, different source, stale pin, or inconsistent retained heads blocks admission. An archive receipt authenticates the trusted observation and does not independently prove a ledger effect.

## Root replacement

1. Independently authenticate the last retained checkpoint and declare compromise or loss of the active root. Freeze privileged registry changes and current offline verification while the transition is incomplete.
2. Compare the registry, witness, custody, and incident audit against the external checkpoint. Quarantine unwitnessed events from a compromised root. An operator can validate a staged, separately retained registry against the pinned vector before explicitly adopting it. The fixture never automatically rewrites a live store.
3. Produce a versioned claim binding the incident, old and replacement fingerprints, new public key, domain, exact external declaration, registry and witness predecessor, custody and audit heads, next epoch, and exclusive first registry sequence. Two of three pinned approval identities sign that exact claim. Duplicate identities, substituted roots, signatures from the old root alone, and stale or competing approvals cannot authorize a transition.
4. The replacement key signs a possession proof bound to the exact archived approval. A separate retained activation and external acknowledgement authorize the next registry event under the new epoch only. The old public key still verifies earlier events. The old private key cannot publish the next event through the active ceremony. Missing acknowledgement or a competing archived head leaves the ceremony blocked.
5. Write an authorized event using the replacement root. Recheck all retained histories and externally acknowledge the next checkpoint. Only then release current evidence again. Preserve earlier signed registry events and witnessed custody bytes.

Registry and archive are separate persistence domains. Process exits around archive commits prove recovery through the exact committed record and separate pin adoption. No timestamp can bypass a registry sequence or archive predecessor. Slice 6 envelope expiry continues to depend on the verifier's trusted UTC clock. The epoch verifier treats its current result as of an independently supplied archive pin. An earlier package can be explicitly verified as historical against a retained checkpoint. A stale package cannot serve as current evidence against a newer pin. The result authenticates the investigator's report and leaves financial verification to the investigator.

## Optional off-host transfer drill

Use separately administered disposable machines or organizational sandbox hosts. Run only against fresh synthetic evidence. Keep private files on their owning host, restrict them before use, and authenticate public keys and pins over an independently administered channel.

1. On the **archive host**, generate a disposable Ed25519 key and export its DER public key. Keep the private file on this host. Send the authenticated public key to the observer.
2. On the **source/observer host**, run `python -m tests.conversation_cross_host_drill prepare --archive-public archive-public.der --output prepared`. This creates an observation and portable synthetic package with no private key corresponding to that archive public key. Register the bootstrap public identities with the archive operator and authenticate the reported bootstrap digest separately.
3. On the archive host, receive the observation and bootstrap JSON as data. Run the following and communicate the new anchor digest separately to the reviewer.

```text
python -m tests.conversation_cross_host_drill receive --store external.sqlite --anchor bootstrap.json --anchor-sha256 INDEPENDENT_BOOTSTRAP_PIN --observation observation.json --archive-private archive-private.pem --output retained
```

4. On the **reviewer host**, verify the redacted package against the independently authenticated anchor and the transferred archive. Use `--historical` only for an explicit earlier as-of review.

```text
python -m tests.verify_conversation_evidence package.json --trust policy.json --external-archive archive.json --external-anchor anchor.json --external-anchor-sha256 INDEPENDENT_CURRENT_PIN
```

5. Withhold the archive or retry a previously retained head while keeping the reviewer pin current. Confirm admission fails. Record actual credential ownership, administrative boundaries, and negative permission probes for each host. The transfer drill proves an independently owned archive boundary only when run under those controls. The full root transition remains covered by the local synthetic rehearsal.

## Recovery evidence and limits

Run `python -m unittest tests.test_conversation_cross_host_recovery` for the quorum, root transition, fail-closed recovery, archive concurrency, role abuse and subprocess interruption checks. The final focused run passed 78 tests in 295.095 s. The full Windows suite passed 427 tests in 623.279 s, including HTTPS and staging browser checks at 390 and 1440 px. Dependency audit, tracked-file, JavaScript and Git diff checks passed. See the exact-head GitHub workflow for the Ubuntu UID result. The rehearsal stages older or missing registry, custody, witness, producer, audit and archive evidence. It rejects combined restored stores when the newer independent pin survives. If every authority and trusted pin is replaced, history is unprovable. The fixture cannot prove the state of an undetected compromise window or certify root administrators who share a host.

The before-and-after ledger hash stays unchanged across recovery, including quarantine and staged restore. Earlier fixtures seed only disposable source evidence before the drill. Epoch-aware registry writes and portable verification are covered. The prior service-incident audit is retained under its original root. Issuing new Slice 6 service-incident audit entries after a root change is outside this rehearsal. Operational controls still need independently retained current pins, monitored key custody, audit retention, authenticated distribution and a separately supervised disaster drill. The next milestone should execute that drill with distinct administrators, including a withheld archive and unavailable quorum. D01-D11 remain open. Operational activation and real trader onboarding remain NO-GO.
