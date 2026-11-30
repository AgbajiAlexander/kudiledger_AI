# KLD-008A — Synthetic conversation engine

The engine converts one supported English or Nigerian Pidgin message into a versioned bookkeeping draft. It runs as a Python component with an enrolled synthetic transport and customer directory. The default dispatcher returns a fake acknowledgement and has no ledger or database write path.

## Supported grammar

| Intent | Supported forms |
| --- | --- |
| Customer | Add customer NAME. Create customer NAME. |
| Sale | NAME bought or buy goods for AMOUNT. She, he or they paid or pay AMOUNT. |
| Repayment | NAME paid, pay or don pay AMOUNT for her, his or their debt. The wording can include me. |
| Expense | I spent AMOUNT on CATEGORY, I spent on CATEGORY AMOUNT, I buy CATEGORY AMOUNT, or I pay for CATEGORY AMOUNT. Categories are fuel, transport, rent and supplies. |

Use an explicit naira symbol for money. Whole amounts and up to two decimal places are supported, with optional valid comma grouping. Integer kobo use the existing ledger conversion and no rounding. For a sale, the preview displays total, paid and their exact difference. Overpayment, invalid or unsupported amounts, compound commands and unclear quantities cannot produce a confirmable draft. The expense grammar accepts the illustrative word today and creates no transaction date. Broad Nigerian Pidgin, unsupported slang and interpreting date phrases are outside this grammar.

Financial commands need a caller-supplied transaction reference. Add it as reference REF on the command or send it separately. Sales and repayments use only customer IDs enrolled in the authorized scoped directory. A unique verified name match can fill the ID. Multiple matches require choose ID, restricted to the current matching candidates. No match calls for a new request using a verified name. Drafts with missing values can be completed through an explicitly supported follow-up or by sending the complete request.

## State and confirmation

The state moves through awaiting details, awaiting customer selection or awaiting confirmation, then confirmed, cancelled, rejected, expired or unknown. A versioned immutable draft binds its ID, enrollment scope, actor, initiating message for that revision, extracted fields, missing fields and timestamps. The SHA-256 commitment binds exact intent and draft content to the authenticated conversation and revision. Confirmation changes state on the same commitment.

A bare yes may confirm the first ready draft in that conversation. Once a ready draft is changed, superseded or expired, confirmation requires confirm followed by the exact active commitment. An unsupported correction invalidates the previous draft. Cancel or no ends pending confirmation. A confirmation received before the current revision or after the ten-minute draft lifetime cannot confirm it. Confirmation from another actor or conversation cannot find the draft. A lost or unrecognized dispatcher response creates an unknown outcome and holds the conversation for future reconciliation. It cannot cause another dispatch.

The engine checks the entire route against the synthetic credential enrollment. It commits a receipt in memory for each stable transport message identity and hashes its exact text and route to detect conflicting reuse. A duplicate reuses its original response. An identical message with a different transport ID receives a separate draft identity. Draft IDs use namespaced UUIDv5. Receipt timestamps are trusted transport metadata and are excluded from the replay hash so delivery time can differ on redelivery.

## Financial boundary and limitations

The confirmation sink is a no-write fake and can only acknowledge the rehearsal or return uncertainty. Confirmed means the user accepted the structured draft. An eventual writer still needs current authorization, authoritative customer selection, durable replay checks, atomic ledger mutation and verified recovery/presentation. The namespaced draft ID is an internal identity. Its mapping to UUIDv4 customer issuance and committed financial recovery UUIDs needs separate durable provisioning and authorization.

The in-memory receipt and draft stores lose state on restart and have no capacity or retention enforcement. Raw message text is processed in memory. The receipt cache keeps hashes and structured replies, which can include customer names, scoped choice IDs and references. Hashes of guessable text are sensitive. The trusted synthetic route and directory inputs stand in for live transport authentication and authorized customer selection. A future implementation needs verified transport origin, live revocation checks, bounded private storage, redaction and approved retention.

Focused tests cover the grammar, exact kobo, clarification, explicit confirmation and cancellation, scope, edits, expiration, duplicate/concurrent delivery and lost acknowledgement. Run python -m unittest tests.test_conversation_engine -v. Release results are recorded by GitHub Actions on the review branch.

The next slice should define durable synthetic message receipt and confirmation storage with live reauthorization and a verified-result boundary. Future WhatsApp and voice adapters need authenticated scoped transport identity, stable delivery IDs, independently reviewed retry rules, consent and privacy controls, and explicit confirmation of uncertain transcription. Operational activation remains NO-GO.
