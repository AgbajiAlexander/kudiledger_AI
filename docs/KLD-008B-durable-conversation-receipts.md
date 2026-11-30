# KLD-008B Slice 1 — Durable conversation receipts

## Scope and threats

The disposable SQLite conversation store reuses the KLD-008A grammar, integer-kobo arithmetic, draft prompts and active-confirmation rule. It adds protection against conflicting delivery, stale editing, unauthorized scope changes and retry after interruption. The application mounts no route for the store. Its default dispatcher acknowledges a synthetic rehearsal and has no ledger write interface.

| Risk | Rehearsed control |
| --- | --- |
| Two workers or a restarted process receive one delivery | SQLite writer transactions and scoped receipt primary keys preserve one reply and revision. |
| A confirmation races with an edit, expiry, cancellation, revocation or scope change | The writer transaction loads current persisted authority and state before accepting the confirmation. |
| An acknowledgement is lost | The reservation is durable before invocation. Duplicate messages and read-only probes do not invoke the sink. |
| A file or local history is replaced | The enrolled file identity and source UUID are checked. A restored snapshot also requires an independently supplied latest fingerprint. |

## Schema and identities

| Relation | Binding |
| --- | --- |
| metadata, enrollment, directory | Explicit synthetic source, account, sender, actor, organization, branch, conversation, credential digest, live intent grants and scoped customer IDs. |
| receipts | One row for each stream and transport message ID. Stores content digest, receipt time, draft reference and structured reply projection. |
| revisions, current, transitions | Immutable numbered revisions, expiration, canonical draft and metadata commitments, a guarded current pointer and append-only transition events. |
| reservations, attempts, outcomes | One reservation per draft and receipt, an optional pre-invocation marker, and an optional terminal synthetic outcome and evidence digest. |

A stream is the versioned hash of account, sender and conversation. A credential must match the exact enrolled route, including actor and organization and branch. Independent enrolled conversations can use the same provider message ID. Within a stream, changes to text or scope conflict. Trusted delivery time is stored separately from message identity. Independent timestamps on redelivery do not change a receipt.

The draft commitment binds its revision ID, scope, intent, validated fields and missing-field markers. A separate storage digest binds revision number, initiating message and expiration. The immutable draft keeps its historic contents when superseded. The one current pointer selects the only revision a valid confirmation can use.

## Confirmation and recovery

1. The store uses BEGIN IMMEDIATE and checks live persisted enrollment and intent capability before processing. Selection uses the current scoped directory and rechecks a selected customer's name and ID before confirmation.
2. Existing matching receipts replay without another state transition. New receipts, revised state and the confirmation reservation commit together. The first ready revision can accept yes. Revisions that replace a previously ready draft require the exact new commitment. Cancellation and expiry are terminal for that revision.
3. The committer rechecks current authority and the bound reservation before recording the attempt marker. It commits the marker before invoking the no-write sink. The request ID derives from the confirmed draft commitment and is reserved only once.
4. An acknowledged, rejected or unknown result commits with the current state update. An absent terminal result on a durable reservation is reported as unknown. A persisted attempt marker reports that execution reached the invocation boundary. A crash between the marker and the call cannot prove whether the sink ran.
5. The read-only receipt probe reports presence, draft persistence, current confirmation eligibility, reservation, attempt marker, acknowledgement and uncertainty. It reveals no customer details or draft IDs. The store issues no automatic retry. A callback failure, lost result or post-reservation revocation may need manual investigation.

User confirmation and synthetic acknowledgement are separate facts. Synthetic acknowledgement never establishes a verified ledger transaction. The production financial authorization resolver is outside this fixture. Persisted enrollment capabilities simulate live authority and are checked in the relevant transactions. The authorization recheck immediately before the attempt marker does not eliminate the cross-resource gap between that commit and invoking the sink.

## Backup, privacy and remaining work

The disposable backup uses SQLite backup. Recovered files must be standalone and match the independently supplied latest source UUID and file SHA-256. Restored views open read-only, consult the separate current enrollment authority and serve exact existing receipts only. A missing receipt remains uncertain. A stale restored file paired with a newer trusted checkpoint is denied. The tests preserve an acknowledged confirmation and an unresolved reservation, then deliver a later message on the live database and reject the earlier backup against the new checkpoint.

Raw transport text and raw credentials are excluded from durable storage. Digests, validated names, references, scoped IDs and structured reply text remain sensitive. The store has no purge, capacity controls or external evidence anchor. A privileged host file owner is outside this synthetic boundary. Independent operational custody, retention and legal-hold handling, production identity and filesystem controls remain pending.

Tests cover separate SQLite connections and actual subprocess exits before draft persistence, after draft or receipt insertion before commit, after receipt commit, after reservation, during dispatch and before or after outcome commit. Fault injection also covers result storage failure. The no-write fixture stores no financial tables.

The next slice should define the authorized ledger dispatcher. Require current financial permission at posting, a verified customer binding, exact operation and confirmation commitment, durable mapping to the existing customer and financial idempotency contracts, and an authoritative recovery outcome before showing any posting success. Existing operational activation stays NO-GO.
