# KLD-007G Slice 3 — Customer creation idempotency

## Existing behavior and threat model

The legacy owner POST at /api/v1/businesses/{business_id}/customers calls AccountLedger.add_customer, which authorizes the owner in an immediate transaction and delegates to Ledger.create_customer. That insert generates a UUID and stores a trimmed name. It has no request identity and names are deliberately nonunique. Internal ledger callers and the default gated test adapter also retain their existing semantics. The standard application mounts neither gated financial router.

An acknowledged request may have committed even when the client times out. Re-delivery, concurrent workers and process exit can otherwise create two customer IDs. Those records can later accumulate separate financial history for the same intended request. Names supply no reliable identity because distinct customers can share a display name. Reusing a key across an actor, organization, branch or operation must not disclose the original customer. A restored older backup can lose both a customer and its replay record.

## Key and canonical request

Only the explicitly configured synthetic branch-write adapter uses customer idempotency. The client supplies exactly one Idempotency-Key header containing a lowercase, hyphenated RFC UUIDv4. Missing, malformed, unsupported, multiple or comma-combined values fail validation. The server does not generate a replacement key. The fixture separately records a trusted fresh issuance for a caller-supplied key before any initial write. This issuance is durable and survives a fresh process; it is a synthetic admission model with no public issuer route.

The request commitment is SHA-256 of canonical JSON containing version 1, customer.create and the validated name after Python str.strip(), precisely matching Ledger.create_customer. Capitalization, interior spacing and all other spelling remain exact. No case-folding, fuzzy matching, automatic linking or name-based deduplication is applied. Equal names with newly issued distinct keys can create distinct customer IDs. A future request format must preserve version-specific matching or deny replay when comparison is uncertain. SHA-256 of a name can disclose guessable data and must be protected.

## Registry and atomic write

The fixture explicitly installs three synthetic tables. The ordinary database initializer and migrations are unchanged.

| Table | Purpose and constraints |
| --- | --- |
| synthetic_customer_source | Pinned source UUID and schema version, plus a monotonic fixture writer freeze. The adapter also pins the enrolled file identity and registry schema digest. |
| synthetic_customer_keys | Each trusted fresh customer key is globally unique. It can transition once from issued to consumed in the same transaction as creation. A missing registry row cannot release a consumed key. A trigger denies reusing these keys for a financial recovery attempt. |
| synthetic_customer_requests | Immutable committed binding from key to operation, organization, branch, initiating actor, canonical request, customer UUID, original UTC creation timestamp, version, state and row digest. Composite foreign keys bind branch to organization and customer to the branch ledger. Constraints and triggers deny deletion, update and replacement. |

Customer creation also checks active financial UUIDs and any D02 retained financial UUIDs, so an old archive cannot release a key into a different operation. The optional synthetic router guards the financial path before posting with a customer-issued UUID. A historical binary without appropriate writer isolation remains unsafe if it can write to the file.

The router authenticates, acquires BEGIN IMMEDIATE, then checks current CUSTOMER_CREATE for the requested scope. The same transaction validates the header, checks source and key continuity, verifies committed linkage or inserts the customer and committed registry row, then commits before returning the ID. An exact replay verifies the stored digest, same actor, organization, branch and operation, and that the original customer still exists in that branch with the original stored name. Missing or modified linkage supplies no permission to recreate a customer. Initial creation and exact replay preserve HTTP 201 and the same response shape containing only id. A conflict, missing trusted history or damaged evidence returns a generic 409. A SQLite lock or storage failure returns a redacted 503. Internal outcomes distinguish CREATED, EXACT_REPLAY, KEY_CONFLICT, SCOPE_CONFLICT, CUSTOMER_LINK_MISMATCH, UNKNOWN_OUTCOME and storage failure. No other financial or recovery capability gives customer-create access.

A client may retry the same exact request with the same key after losing the response. Keep the key and original details if the outcome is uncertain. A 409 with unresolved history requires investigation. A new key is for a genuinely distinct customer creation request.

## Concurrency, crash and restore results

Identical and conflicting submissions ran through separate SQLite connections and distinct processes. Same-key submissions created one customer; differing payloads under that key conflicted. Separate connections competing with revocation, customer renaming and the durable fixture freeze observed the newly committed control state before returning a replay. An actual subprocess exited before the customer insert, between customer and registry inserts, after the registry insert before commit, and after commit before HTTP response. The first three left neither committed effect. A restarted process recovered the postcommit ID without creating another row. A separate injected SQLite failure exercised the 503 response and transaction rollback.

The disposable backup includes both customer and registry. Exact replay after restore uses a fresh authenticated session. The history commitment covers customer, request, scope, financial/recovery and present D02 replay records while excluding session and invitation sanitation fields. The restored policy compares the selected verified backup identity and restored history to a separately supplied latest checkpoint. A matching restore can return an exact existing identity. New requests remain disabled in the restored policy. When a later source creation advances the trusted checkpoint, the old restore rejects replay even though its customer and registry tables are internally consistent. It does not import or recreate the later customer.

The external checkpoint and trusted issuer are synthetic. A consistent old backup and checkpoint can omit later effects if custody supplies a stale pair. Real deployment requires independently current evidence of history, approved writer fencing and admission, separately controlled custody and a reconciliation procedure. The source fingerprint and local append guards do not protect against a privileged actor replacing all trusted inputs. The fixture freeze applies to this customer adapter. It provides no proof of host-wide writer shutdown.

## Financial history and message redelivery

The fixture preserved whole-row commitments for all financial tables and exact **7,498 kobo** outstanding. The replay and distinct same-name commands did not change sales, repayments, corrections, references or historical customer links. A local HTTP fixture simulates a lost message acknowledgement, concurrent re-delivery with one stable key, a changed command under that key, and a separate command for a second customer with the same name. No external messaging APIs are used. Mapping a real transport identifier to a stable request identity requires separate scope, lifecycle, deduplication and privacy review.

Run python -m unittest tests.test_customer_creation_idempotency tests.test_branch_writes tests.test_financial_authorization tests.test_replay_retention tests.test_case_recovery_investigation tests.test_fence_restore_admission -v. The [redacted synthetic evidence](KLD-007G-synthetic-customer-idempotency-evidence.json) contains opaque commitments, customer counts, before and after financial summaries and tested restart, conflict and restoration outcomes. Raw names and credentials are excluded. Synthetic corruption tests modify disposable projections to prove rejection. No automatic deletion or expiry is provided.

## Activation status

All eleven blockers remain open. Operational D06 requires approved identity and customer field policies, reviewed API and messaging integration, authoritative durable cross-worker request identity, independently verified backup/replay continuity, physical-device testing, independent human security acceptance and explicit product-owner authorization. Next, review the customer identity and transport request contract with product and privacy, then plan observed mobile and messaging interruption tests under separately approved synthetic scope.

Staff financial activation and real onboarding remain NO-GO. Compatibility remains the default, DigitalOcean remains paused and billing remains disabled.
