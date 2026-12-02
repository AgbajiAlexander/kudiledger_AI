# Stage B laboratory mobilization

Exercise revision: `148723e1a4e786c2cfd3e4b607a5eb8b91317c06`. [Post-merge release gate](https://github.com/AgbajiAlexander/kudiledger_AI/actions/runs/46936196828). Stage B is NOT_VERIFIED. Operational signoffs are PENDING. Production is NO-GO.

Use the [19-stage checklist and ten authorization probes](KLD-008B-three-host-evidence-acceptance.md), [execution record schema and commands](KLD-008B-recovery-execution-readiness.md), [custody procedure](KLD-008B-independent-evidence-custody.md), and [governance and signoff procedure](KLD-008B-independent-administrator-signoff.md). The [infrastructure preflight](infrastructure-preflight.md) addresses staging and pilot infrastructure. Its single-VM cost model does not qualify a Stage B lab.

## Minimum planning envelope

For each role use a disposable private Linux system with Git, the baseline's CI Python version, pinned dependencies, OpenSSL, UTC clock synchronization, restricted local storage and audit capture. Start with 1 vCPU, 2 GiB RAM and 20 GiB usable disk per role. These are unbenchmarked planning assumptions. Reserve additional archive capacity for the original, clean backup and staged candidates, and witness capacity for a second protected evidence copy. Confirm headroom during preflight. Plan for two supervised half-day sessions, including preflight, plus review time. Allow 48 billable hours if an approved paid option is used.

| Host | Function and required separation |
|---|---|
| A | Synthetic source and custody. Private fixture ledger, source keys and read-only evidence export. |
| B | Archive and restoration audit. Local staging capacity and archive key. No source write authority or witness keys. |
| C | Witness and independent retention. Read-only public evidence intake, local retention key and independently held current pins. No source, archive or approver private keys. |

Guest isolation separates VM operating systems. Independence also requires separate administrative control over VM consoles, recovery accounts, snapshots, storage, backups and key access. One person or unrestricted team controlling all three VMs, their common hypervisor, identity recovery or storage can defeat that separation. Separate accounts or providers are candidate controls. The independent reviewer must verify effective access paths, including break-glass and support access. Use private, deny-by-default connectivity and authenticated transfer of public evidence only. Keep key stores and writable mounts separate.

| Candidate, all unapproved | Estimated incremental cost and limitations |
|---|---|
| Existing independently administered lab machines | US$0 in new compute fees if available. Staff time, power and protected storage excluded. |
| Borrowed institutional sandboxes or a mixed lab | US$0 only if covered by existing allocation or credits. Confirm terms, private networking and underlying administrator access. |
| Three short-lived VMs in independently controlled environments | Illustrative, unverified rate US$0.02-0.05 per VM-hour. Three hosts for 48 hours gives US$2.88-7.20 compute only. Storage, backups, network fees, taxes and staff time excluded. Obtain a quote and approve a cap before any spend. Provider billing may continue while a VM is powered off. [Example billing model](https://docs.digitalocean.com/products/droplets/details/pricing/) |

No candidate is booked, no provider is selected, and no spend is authorized. Use existing equipment first if its independence can be demonstrated.

## Roster and eligibility

| Seat | Assignment rule |
|---|---|
| Source, archive, witness administrators | Three separate authenticated principals, each with a named alternate and no shared unrestricted administration. Witness retains latest heads through independent custody. |
| Registry custodian and incident commander | Registry operates authorized synthetic ceremony only. Commander owns freeze, communications and escalation, with no quorum override. |
| Three recovery approvers | Separate authorized identities with individually controlled keys. Two distinct, currently eligible approvers must sign the same exact current claim. Disabled, unavailable, stale and duplicate approvals do not count. |
| Operator, independent verifier, security reviewer, product owner | Four distinct signoff identities in that order. Document conflicts and exclude participants from independent review of their own actions. Merge approval and operational authorization are separate. |

Keep names and contact details in a restricted roster. Record role, primary, alternate, authority reference, pseudonymous UUID, independently authenticated public fingerprint, custody location and conflict check. Each owner retains their own private credential. Distribute the trust anchor and expected trust, manifest, retention and signoff heads through a separately authenticated channel. Record sender, recipient, digest, timestamp and acknowledgement. Preserve the last acknowledged predecessor and never use the evidence bundle as the source of its own expected pins.

## Decision register

| Owner | Outstanding decision or evidence |
|---|---|
| Product owner | Approve candidate hosts, window, synthetic scope, spend cap if applicable, authorized roster and alternates, escalation contacts, retention period and disposal authority. |
| Independent security reviewer | Verify privileged-access and common-control map, key custody, pin channel, operator conflicts, denial evidence and final provenance. Record pass, rejection or evidence still needed. |
| Host administrators | Confirm capacity, private connectivity, approved revision, tooling, UTC, access policy, separate stores, persistent synthetic fixture placement and canary paths. Supply observed preflight evidence. |
| Independent verifier | Confirm exact commit, authentic current pins, all 19 stage records and ten probe records, before-and-after financial and sidecar hashes, and the final signoff predecessor chain. |
| Incident commander | Confirm freeze authority, contacts, acknowledgement path and incident hold. Escalate unresolved outcomes to security reviewer and product owner. |

## Read-only preflight and evidence worksheet

1. Confirm the roster, revision and host selection are approved. Run the linked read-only preflight on each host. Independently confirm access and management-plane boundaries, separate key custody and pin delivery. Review the placement of the persistent synthetic source and custody fixture. The one-shot transport bootstrap does not supply that persistent configuration.
2. Complete a tabletop walkthrough of the 19 stages. Reserve a synthetic evidence and audit directory per custodian. Record the expected artifact and independent pin source before scheduling the supervised exercise.
3. Use these worksheet fields before generating the canonical records from the linked schema. Leave observations and decisions pending until obtained.

| Record | Required fields |
|---|---|
| Host preflight | Role and host UUID, admin UUID, exact commit, clean status, runtime checks, management-plane owner, trusted fingerprint, audit reference |
| Stage or probe | Exercise UUID, stage or probe ID, actor, UTC time, expected outcome, actual outcome, acknowledgement or denial, audit file digest, evidence custodian |
| Finance | Witness, UTC time, before/after ledger and WAL, SHM and rollback journal hashes, explicit absence, quiescence evidence |
| Signoff | Authorized role and UUID, exact commit, report digest, observation head, predecessor, decision and signed envelope reference. Follow the linked canonical signoff procedure. |

Stop on missing or stale pins, shared unrestricted access, unexpected permission, interrupted acknowledgement, a digest mismatch, changed ledger or sidecars, or insufficient quorum. Freeze the affected operation and preserve original evidence. Notify the incident commander, independent security reviewer and product owner through the roster. Only reconcile against an independently retained predecessor. Retain redacted evidence under separately controlled, access-logged custody. Exclude private keys, raw ledger files and account details from reviewer bundles. Dispose of temporary material only after verified handoff and release of any incident hold.

Acceptance requires genuine observed separation, all required records and underlying audit files, unchanged financial bytes and four genuine decisions. No protocol or application gap has been demonstrated. If the approved-host walkthrough cannot configure the persistent fixture under separate custody, capture the exact failed step before proposing a tooling change.
