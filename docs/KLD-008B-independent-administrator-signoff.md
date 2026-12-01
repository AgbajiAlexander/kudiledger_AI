# Independent administrator exercise and governance signoff

Use disposable synthetic records to rehearse archive loss, restoration and root recovery. The exercise needs three separately administered hosts for cross-host evidence. Operational deployment remains NO-GO.

## Administrators and key custody

| Principal | Authorized control | Boundary to demonstrate |
|---|---|---|
| A, source and custody | Synthetic source and custody commitments | Cannot write B's archive or C's retained pins, or read approval keys |
| B, archive and restoration | Archive acceptance and restoration audit | Cannot write the ledger, read approval keys or alter C's pins |
| C, witness and retention | Witness verification and separately signed retention | Cannot alter the source or archive and cannot sign root approvals |
| Registry custodian | Registry and root ceremony under existing policy | Cannot waive approval quorum or overwrite retained history |
| Three recovery approvers | Each owns one approval key | Two distinct eligible approvals required. Each key stays with its administrator |
| Incident commander | Declare, freeze, coordinate and communicate | No authority to substitute for a signer |
| Independent security reviewer and product owner | Assess evidence, risks and return-to-service decision | Separate from execution and each other |

Use the same clean approved commit and dependencies on each host. Follow the [existing operator commands and host setup](KLD-008B-independent-recovery-exercise.md) and run `python -m tests.run_independent_recovery --help`. Provision disposable credentials on their owning hosts. Use separate administrator accounts, least-privilege OS groups, owner-only key directories and no shared writable security volumes. Exchange only bounded canonical signed evidence, public keys and commitments. Authenticate the bootstrap anchor and signer fingerprints through a second independently controlled channel. Record the channel, UTC time, authenticated principal and digest in the exercise log.

The independent reviewer must authenticate role assignments and administrative control through account and privilege inventories, observed access checks and protected audit events from each host. Capture foreign-key read and foreign-journal write denials from each relevant role using disposable files. Keep private keys, account credentials and financial descriptions outside all packets. Hostnames, screenshots and self-attestations do not prove administrative independence.

## Three-host procedure

Use the cross-host transport and command examples linked above. Preserve original files and record each stage's expected and observed result, role, time and public evidence digest. Halt the affected transition on any mismatch.

| Stage and operator | Input and expected evidence | Failure action |
|---|---|---|
| 1. Each principal provisions keys | Signed roster or verified public fingerprints and separately administered key stores | Reject shared credentials or overlapping authority |
| 2. C authenticates anchors | Out-of-band fingerprints and exact approved checkout | Stop on inconsistent pins or commit |
| 3. A transfers commitments | Send source, custody and registry references over bounded transport | Preserve the exact envelope on interruption |
| 4. B accepts external history | Verify predecessor and publish signed archive acceptance | Check existing acknowledgement after response loss |
| 5. C retains accepted pins | Run `retain` with the previously acknowledged retention head | Halt on missing predecessor or conflicting head |
| 6. C verifies commitments | Compare source, archive, custody, registry, witness, audit and epoch to independently received pins | Preserve disagreement and freeze |
| 7. B simulates archive loss | Isolate disposable archive from service and keep originals and current C pin | Stop if the exercise risks original evidence |
| 8. B and C evaluate authentic candidate | Stage an isolated backup matching C's current pin and verified schema | Discard candidate admission on any mismatch |
| 9. C rejects invalid candidates | Exercise stale, incomplete, corrupted and incompatible epoch histories | Any acceptance fails the exercise |
| 10. B records authorized restoration | Run `record-restoration`, C retains audit head, then `check-restoration` before admission | Keep restoration staged if approval, audit or retained pin is missing |
| 11. Incident commander withholds approvers | Record zero and one available eligible signers | Preserve real keys and log only public identities |
| 12. Registry custodian demonstrates freeze | `verify-quorum` with zero, one or duplicated approvals must reject | Halt if any request advances |
| 13. Two approvers authorize exact claim | `request-root` then separate `approve-root` runs, verify current incident and claim digest | Reject stale, conflicting, disabled and repeated approvals |
| 14. Registry custodian activates | Existing root ceremony verifies possession proof and advances epoch once | Freeze if activation is incomplete or the head diverges |
| 15. C acknowledges fresh checkpoint | Retain new epoch, preserved restoration audit and exact predecessor | Treat transition as incomplete until acknowledged |
| 16. Independent verifier checks history | Verify prior epoch with historical status and resolve freshness against independent current pin | Quarantine conflicts and keep offline evidence historical |
| 17. A and verifier check financial bytes | Compare witnessed before and after digests of isolated, quiescent database and any sidecars | Freeze and investigate any byte change |
| 18. Signoff roles submit separate records | Verify exact-report signatures and send fresh signoff-head pin out of band | Keep absent records PENDING and halt after rejection |

## Archive loss and interrupted operations

| Case | Required result |
|---|---|
| Temporarily unavailable | Freeze transition and preserve the independently acknowledged pin |
| Fully lost with surviving pin | Stage only an authentic candidate matching that pin |
| Authentic matching backup | Validate history and schema, record authorized restoration and obtain C's retention before admission |
| Stale backup | Reject against C's newer pin |
| Corrupt or incomplete backup | Reject and preserve error evidence |
| Mixed root epochs | Validate every accepted transition, reject inconsistent epoch links |
| Archive and current pin lost | Freeze. Local metadata cannot establish the missing current head |
| Conflicting restoration claims | Check retained predecessor and authorization before accepting. Freeze and preserve both claims on disagreement |

For a lost acknowledgement after transfer or commit, verify the exact recorded envelope against the independently acknowledged predecessor before retrying. Retry the identical signed request only under the protocol's replay rules. Treat incomplete approval as absent. Hold activation until C acknowledges the new checkpoint. For concurrent restoration or root requests, preserve both public digests and verify the accepted chain against C's pin. Reject stale offline heads and conflicting evidence bundles. Keep original backups and restoration audit append-only under separately controlled custody.

## Evidence and signoff

Generate the local rehearsal from a clean checkout using `python -m tests.run_independent_recovery report --output <new-report.json>`. The canonical report records exercise ID, version, commit, domain, scenario outcomes, evidence references and financial byte result. The attached archive and retention history carries signer and approver identifiers. The local report classifies administrative steps as SIMULATED. It cannot represent observed host permissions.

For an actual exercise, retain a separate per-stage log with authenticated host and administrator role IDs, exercise ID, exact commit, protocol versions, UTC times, expected and actual results, negative permission evidence, source and witness provenance, initial and final checkpoints, approval identities, bank-free financial hash checks, missing evidence and limitations. Digest this log and its evidence inventory for reviewers. Use VERIFIED_CRYPTOGRAPHIC for signatures and commitments, VERIFIED_LOCAL_OS for observed OS checks, VERIFIED_CROSS_HOST only after independent observation of separate administration and permission denials, SIMULATED for fixtures, NOT_VERIFIED for absent evidence, and FAILED for failed checks.

The read-only `review-signoff` command verifies the Slice 9 canonical exercise package and signoff chain. An independently controlled reviewer supplies canonical trust JSON with `version` (1), `commit`, `report` (SHA-256 of exact file), `anchor` (canonical anchor SHA-256), `retainer` (public key hex), `retention_head`, `roster` and `mode`. Obtain the expected trust JSON digest and latest signoff head from independently authenticated custody. Never derive the expected values from the packet under review. A local synthetic rehearsal may prepare an explicitly synthetic trust file for reproducibility.

```text
python -m tests.run_independent_recovery review-signoff --report report.json --trust trust.json --trust-sha256 <approved-digest>
python -m tests.run_independent_recovery review-signoff --report report.json --trust trust.json --trust-sha256 <approved-digest> --signoffs signoffs.json --signoff-head <independently-acknowledged-head>
```

A human roster registers distinct UUID identities and public keys for `operator`, `independent_verifier`, `security_reviewer` and `product_owner` in that signing order. Use mode `human` after independently authorizing the roster. Each principal, from their own environment, uses the existing `tests.conversation_identity.wire` function with their private key, `tests.conversation_admin_signoff.SIGNOFF` and a claim with fields `version`, `role`, `identity`, `previous`, `exercise`, `commit`, `report`, `review_evidence` and `decision`. The first predecessor is the zero hash. Later predecessors are SHA-256 of the prior canonical envelope. The review evidence digest identifies the separate reviewed records or decision memorandum. Decisions are APPROVED or REJECTED. Assemble envelopes as canonical JSON with `version` (1) and `records` (ordered array), preserve each acknowledged head independently, and stop appending after rejection. A restarted review needs independently authorized new evidence. No signing CLI issues a human decision.

The verifier checks chain consistency as of the supplied independent pins. It cannot determine whether offline pins remain current, validate control of a physical host, or give permission to deploy. Actual cross-host exercise records require manual review alongside the signed rehearsal package.

## Quorum-loss governance

The incident commander freezes root changes when latest-pin provenance is lost, a compromise is suspected, independent evidence conflicts or fewer than two eligible approvals remain. Notify the product owner and independent security reviewer through pre-agreed channels, and record UTC event times, role IDs and acknowledged recipients. The registry custodian preserves old and proposed root commitments and disables compromised approvers only under the existing authorized procedure. The archive administrator and witness administrator preserve separate signed history and checkpoints. Keep unavailable approvers unavailable until independently reauthenticated. Review suspected compromise with an independent reviewer and preserve supporting evidence.

Keep root replacement frozen during permanent quorum loss. There is no expiry, administrator override or emergency bypass. Any future exception requires separately reviewed governance and cryptographic implementation. Return to service requires authenticated continuity, the existing quorum, successful financial byte checks, incident evidence reviewed by independent security, and an explicit product-owner decision. Exclude involved or conflicted principals from independent review.

CI checks synthetic protocol and regression behavior. The Ubuntu UID drill checks local OS boundaries. Cross-host administration is **NOT VERIFIED**, human decisions are **PENDING**, and deployment is **NO-GO**. Coordinated loss of current pins, colluding administrators and permanent quorum loss remain material threats. The next milestone is a supervised synthetic exercise on three separately administered approved hosts with independently collected evidence and manual governance decisions.
