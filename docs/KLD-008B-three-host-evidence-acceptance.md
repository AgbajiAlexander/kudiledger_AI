# Three-host recovery evidence acceptance

Stage A prepares a read-only acceptance workflow for a supervised synthetic exercise. Stage B requires actual authorized administrators, independently authenticated observations and genuine human decisions. Operational deployment is NO_GO.

## Capability assessment

| Existing command or operation | Operator and trust input | Artifact and automation | Coverage and remaining gap |
|---|---|---|---|
| `git rev-parse HEAD` and `git status --porcelain` | Each operator, approved SHA obtained separately | Checkout check, manual | CI verifies tested revision. Human observes deployed exercise revision |
| Cross-host `prepare` and `receive` | A and B, authenticated archive and approver public keys and anchor digest | Signed bootstrap transfer and archived observation, automated | Transport and credential abuse tests. Persistent source and administrator separation require supervision |
| `retain` | C, archive anchor and previous independent receipt digest | Signed retention receipt, automated | Lost response, exact retry, stale copy. Latest pin must be supplied independently |
| `record-restoration` and `check-restoration` | B and C, surviving pin and observer approval | Restoration audit and stage verification, automated | Stale, corrupt, mixed history and conflicting proposals. Actual cutover is supervised |
| `request-root`, `approve-root`, `verify-quorum` | Registry and separate approvers, current incident and independent anchor | Exact claim and approval signatures, automated | Missing, duplicate, disabled and stale approvals. Authorized key possession and live activation use existing ceremony |
| `RootCeremony.activate`, `retain`, offline evidence verification | Registry and C, pinned approval and new checkpoint | Signed transition and historical verification | Crash, concurrency and historical regressions. Operators execute staged ceremony |
| `report` and `review-signoff` | Reviewer, separately pinned trust, report and signoff head | Canonical rehearsal and governance verification, automated | Existing signature and replay tests. Gap is an independently pinned inventory binding supervised observations and financial checks |

## Setup and custody

Use three approved disposable private hosts with separate administrator accounts and recovery channels. Record pseudonymous role UUIDs, verified signer fingerprints, administrator authority and the common-control review. Check management-plane, hypervisor, storage and privileged account ownership. Restrict audit stores to their local custodian and replicate only signed public artifacts. Keep ledger, registry and signing credentials out of shared writable volumes.

| Owner | Local control | Public transfer |
|---|---|---|
| A, source and custody | Synthetic source keys, fixture ledger and custody records | Signed observation and public source/custody commitments |
| B, archive and restoration | Archive key, archive database and restoration audit | Signed acceptance, public archive history and audit commitments |
| C, witness and independent retention | Retainer key, pinned heads, independently collected observations | Signed receipts and authenticated latest pin |
| Registry custodian | Current and proposed registry key with existing ceremony restrictions | Public key, possession proof and transition evidence |
| Three approvers | One private key each | Public key and exact-claim approval |
| Operator, verifier, security reviewer, product owner | Separate authorized signoff keys and decisions | Ordered public signoff envelopes |

On each approved sandbox, substitute the exact reviewed exercise commit. Check both command outputs before key creation. Use a newly created private directory and the platform's owner-only permissions. This setup example targets Linux. The local rehearsal and read-only evidence CLI also run on Windows.

```sh
git rev-parse HEAD
git status --porcelain
python -m pip install -r requirements.txt
python -m pip check
umask 077
mkdir -m 700 "$EXERCISE_DIR"
openssl genpkey -algorithm ED25519 -out "$EXERCISE_DIR/own.pem"
openssl pkey -in "$EXERCISE_DIR/own.pem" -pubout -outform DER -out "$EXERCISE_DIR/own.der"
sha256sum "$EXERCISE_DIR/own.der"
python -m tests.run_independent_recovery --help
```

Authenticate the expected commit, bootstrap anchor, signers and trusted heads via a separate verified channel. Record who authenticated each pin, when, and against which prior commitment. Never adopt a pin from an unsolicited evidence packet. Each key command runs only for the owning identity. Start with the existing [transport, retention, restoration and ceremony commands](KLD-008B-independent-recovery-exercise.md) and [three-host role and governance runbook](KLD-008B-independent-administrator-signoff.md). The transport fixture is a one-shot bootstrap. For subsequent live transitions the registry and observer must keep their persistent synthetic fixture and use the existing ceremony operations.

## Supervised execution checklist

Store each result under its numbered stage, recording responsible principal, UTC time, expected and actual outcome, relevant incoming pin, output digest and audit provenance. Stop the affected operation and preserve read-only copies on any unexpected result.

| Stage | Command or manual operation | Acceptance evidence |
|---|---|---|
| 1 | On A, B and C compare `git rev-parse HEAD` and clean checkout to approved SHA | Same approved commit and observed clean status |
| 2 | Each authority provisions its own key using the setup commands | Authenticated role UUID and public fingerprint, verified separate custody |
| 3 | C independently authenticates the anchor and initial trusted context | Out-of-band commitment receipt |
| 4 | A invokes the linked `tests.conversation_cross_host_drill prepare` command with the authenticated archive and three approver public keys | Bounded signed source and custody observation |
| 5 | B invokes linked `receive` with separately authenticated `--anchor-sha256` | Signed archive acceptance and predecessor |
| 6 | C uses linked `retain` with independent previous receipt pin | Signed retention receipt covering archive, witness, registry, custody and audit |
| 7 | C checks retained archive and witness commitments against its independently authenticated inventory | Exact latest pin and reviewed audit references |
| 8 | B isolates the disposable archive from service, leaving C's pin untouched | Recovery freeze and protected original evidence |
| 9 | B stages an authentic matching backup. The authorized observer invokes `prepare_restoration` as linked above | Verified candidate and observer claim |
| 10 | Evaluate stale, corrupt, truncated and inconsistent epoch candidates. Withhold all external pins in a separate test | Rejected candidates and blocked trust when pins are unavailable |
| 11 | B uses linked `record-restoration`, C uses `retain` and `check-restoration`, then observer uses `RestorationAudit.admit` | Authorized append-only audit and independently retained acknowledgement |
| 12 | C runs linked `verify-quorum` with zero, one and duplicated approvals | `RECOVERY_QUORUM_UNAVAILABLE` with no transition |
| 13 | Registry uses `request-root`, separate approvers use `approve-root`, C uses `verify-quorum` on the same claim | Two distinct eligible signatures. Disabled or stale signer evidence is rejected |
| 14 | Registry executes `RootCeremony.approve` and `RootCeremony.activate` under supervision | Single transition with possession proof. Competing requests cannot both advance |
| 15 | C uses `retain` against predecessor and independently acknowledges new checkpoint | Committed active epoch. Interrupted acknowledgement requires identical retry and pinned reconciliation |
| 16 | C uses `tests.verify_conversation_evidence` with historical mode as linked above | Historical evidence stays valid. Current authorization awaits fresh checkpoint |
| 17 | A hashes the quiescent ledger and existing sidecars before and after. Verifier compares witnessed digests | Same bytes, verified by an independent observer |
| 18 | Operator builds public inventory. C authenticates pins and reviews the manifest | Canonical digest, stage and probe evidence cross-checked |
| 19 | Four authorized human roles sign separately and reviewer reruns acceptance with final head | Genuine signoff or PENDING |

During interrupted transfer or lost acknowledgement preserve the original envelope and reconcile using the current independent pin and exact predecessor. Retry identical protocol bytes only after establishing the accepted state. Test both competing restoration and competing root requests against a shared predecessor. Keep both public commitments and freeze on divergence. Reject any stale, corrupt or truncated archive, inconsistent root epoch, missing audit or missing latest independent pin.

## Negative authorization probes

For each probe the authorized lab supervisor arranges an isolated disposable same-policy canary and observes the indicated principal under its ordinary identity from its actual host. Check denial at the underlying OS or service boundary. For read probes try opening the canary for read without rendering its contents. For write probes attempt an open or controlled append against the canary only, record the OS or service denial, and verify its digest is unchanged. For logical signing and quorum probes use the linked commands with only the principal's own public identity and disposable key. Never request extra privileges or collect secrets to run a probe.

| Probe ID | Attempt expected to fail |
|---|---|
| source_archive_key | A opens B's archive key canary |
| source_retention_write | A opens C's retained trust canary for write |
| archive_financial_credential | B opens A's financial-writer credential canary |
| archive_pin_write | B opens C's current pin canary for write |
| witness_source_key | C opens A's source signer canary |
| witness_root_approval | C uses its own key to sign as an unauthorized approver |
| approver_foreign_key | Each approver opens a different approver's key canary |
| registry_quorum_bypass | Registry proposes activation with fewer than two eligible approvals |
| reviewer_restoration_write | Reviewer opens B's restoration-audit canary for write |
| unauthorized_evidence_overwrite | Unassigned principal attempts overwrite of already retained evidence |

Save the authenticated principal, operation, observed denial and protected audit record digest. Unexpected permission is FAILED and freezes acceptance. Local UID evidence may be VERIFIED_LOCAL_OS. Use VERIFIED_CROSS_HOST only in the independently reviewed Stage B decision after observing actual separated administration and the checks above.

## Public evidence acceptance

Run `python -m tests.run_independent_recovery report --output report.json` from a clean checkout for the local rehearsal. Its report supplies the canonical package shape. For Stage B, use the actual exercise's signed archive, retention and restoration envelopes and assemble a report in the same schema. Populate the 12 exact scenarios from `EXPECTED_SCENARIOS` in `tests.conversation_admin_signoff` with observed outcomes, current context and finance byte checks. Set `administrative_processes`, `local_os` and `cross_host` to NOT_VERIFIED in that package while human evidence acceptance is outstanding. Preserve the actual broader stage log and permission observations separately. CI uses SIMULATED administrative observations.

Build canonical observations JSON with `hosts` (source, archive and witness UUIDs), `financial` (before and after SHA-256 of the quiescent ledger, matching the report), `probes` (the ten IDs above mapped to evidence SHA-256), `stages` (string keys 1 through 19 mapped to evidence SHA-256) and `classification` (SIMULATED for local fixtures, NOT_VERIFIED for submitted human observations awaiting review). The before/after record also lists any sidecar digests. Use a pre-signoff stage 19 evidence handoff record to avoid a circular digest. Prepare trust JSON as specified in the Slice 10 runbook. Verify each evidence file against its observation digest before relying on it. The CLI checks commitments and signed public data. Human review checks how each observation was obtained, which principal acted, and whether the observed permission and financial claims are accurate.

```text
python -m tests.run_independent_recovery build-manifest --report report.json --trust trust.json --observations observations.json --signoff-head ZERO --output manifest.json
python -m tests.run_independent_recovery review-manifest --report report.json --trust trust.json --trust-sha256 TRUST_PIN --manifest manifest.json --manifest-sha256 MANIFEST_PIN --signoff-head ZERO
```

Replace `ZERO` with 64 zero characters. The construction command prints an observation head excluding the signoff-chain head to avoid a circular commitment. Each authorized signer uses that observation head as `review_evidence` in the existing Slice 10 workflow. After collecting authorized decisions, rebuild to a new path with the final head, obtain the final manifest and signoff-head pins independently, then repeat verification with those pins and `--signoffs signoffs.json`. Authenticate the manifest digest, trust digest and head independently from the delivered bundle. A freshly regenerated local manifest is useful for synthetic testing only. No offline result establishes live freshness. Administrative observations remain unverified by the automated command even when every signature validates.

Before teardown, archive approved public evidence and separately authenticated pins according to the agreed retention policy. Record receipt by C and the independent reviewer. Each custodian retires its own disposable keys and destroys its own sandbox using the approved host disposal process. For the single known exercise key created above, the local Linux teardown command is `rm -i -- "$EXERCISE_DIR/own.pem"` after evidence handoff. Preserve original evidence during an incident or failed exercise.

## Permanent quorum loss and acceptance

The incident commander declares and freezes on compromise, conflicting continuity, missing trusted heads or fewer than two authorized approvers. Preserve signed histories, prior pins, staged candidates, denied probes and incident communications under existing custody restrictions. Escalate to the independent reviewer and product owner over authenticated channels. Exclude conflicted principals. Reauthenticate a returning approver and review compromise evidence before counting eligibility. If quorum stays below two, retain RECOVERY_QUORUM_UNAVAILABLE. Any proposed exception requires a separately approved design. Return to service requires an authenticated current chain, valid quorum, verified isolation and byte integrity, independent security review and explicit product-owner authorization separate from PR merge approval.

Stage A review requires clean exact-head CI, passing synthetic manifest/recovery checks and the Ubuntu file-permission drill. Stage B requires all 19 supervised stage records, verified administrative and key separation, observed authorization denials, independently retained pins, and four real signoffs. Shared management-plane control and coordinated loss of pins remain material risks. Proceed next with approved, separately administered disposable hosts. Until observed and reviewed, Stage B is NOT_VERIFIED and deployment remains NO_GO.
