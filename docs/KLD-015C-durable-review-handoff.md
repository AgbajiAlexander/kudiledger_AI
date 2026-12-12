# KLD-015C durable synthetic review handoff

The local library atomically commits an accepted transport receipt and one logical review. Authenticated identical replays return the same status and opaque review ID, including with a new delivery ID. Receipt acceptance conveys no draft confirmation, posting authority or financial outcome. No webhook, production conversation engine, provider sender or ledger writer is mounted.

## Storage and migration

The existing dedicated SQLite inbox keeps its application ID, keyed replay identifiers, outcome and inbox key pin. Version 1 adds `reviews` with an opaque review ID, keyed channel scope, lifecycle state, attempt count, lease deadline, token hash and delivered flag. Pending rows carry minimal synthetic review data for release and fresh lookup. This includes normalized text, sender reference, original delivery and message IDs, event time and the actor/link snapshot. A keyed tag binds that payload to the review and scope. Raw request bytes and signatures are excluded.

Migration creates the table and an unresolved marker for each distinct legacy accepted message in one transaction. The verified receipt can still be replayed. An authorized matching replay may scope its marker, and the original text remains absent. Interrupted migration rolls back and restarts from the 015B shape. Unrelated database files and wrong inbox keys fail closed. Terminal transitions remove the logical payload and lease secrets. This does not guarantee physical erasure from SQLite files or backups. Use disposable storage and synthetic data only.

## Lifecycle and consumer contract

| State | Transition |
|---|---|
| Ready | New accepted receipt and authenticated payload commit together. |
| Claimed | A local consumer claims one eligible review via `claim(now=...)`. An immediate transaction serializes competing claims. The returned random token is required for both delivery and acknowledgement. |
| Retryable | Expiry after 30 seconds releases the lease for another claim. The new claim has a fresh token and the same review ID. |
| Acknowledged | The current claim must have called `deliver` and remain valid. `acknowledge` records completion and clears the payload. |
| Quarantined | A valid conflicting replay invalidates a pending review in its own scope and preserves the original transport receipt. |
| Unresolved | A legacy missing payload, failed payload integrity check, or exhaustion of three claims needs supervised reconciliation. No text is released. |
| Revoked or expired | The actor must still be uniquely linked, active and consenting, with the expected organization, branch, and unchanged actor/link binding. Invalid authorization revokes the review. The event freshness deadline can expire it. |

Use the same inbox key on restart and a trusted, nondecreasing clock supplied by the synthetic harness. Recheck current authorization at claim, delivery and acknowledgement. A newly committed revocation visible through lookup prevents the subsequent step. This local callback does not establish an atomic reservation against a future external identity authority.

The handoff is at least once within the bounded retry policy. If a worker stops after processing but before acknowledgement, a later worker can see the same logical review. A synthetic consumer should key idempotent processing to `correlation_id`; delivery does not prove the consumer processed it. Do not interpret this as exactly-once delivery or connect financial effects. Claim tokens are omitted from their repr and only hashes are persisted. Review state and receipts contain no text. Text may exist in a worker’s memory after release, so revocation cannot retract prior disclosure.

## Verification

Run `python -B -m unittest -v tests.test_synthetic_transport tests.test_durable_synthetic_review`. Subprocess tests interrupt migration, admission before and after commit, claim, delivery and acknowledgement. They verify current actor and scope checks, clock expiry, opposing workers, stale tokens, conflict quarantine and payload tampering. A seeded financial SQLite ledger stays byte-identical across the crash and replay path.

DEC-01 through DEC-09 remain open. A live identity provider, durable consumer-side idempotency, reconciliation workflow, approved retention, and separately reviewed channel write authorization are future work. The approved PRD and production activation state are unchanged.
