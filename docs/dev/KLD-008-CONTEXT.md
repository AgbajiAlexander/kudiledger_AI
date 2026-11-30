# KLD-008 context

- Milestone KLD-008A. Branch feature/KLD-008A-synthetic-conversation-engine.
- Baseline 06a983d7eedf3240fac31e357b96e26bee9b5bbf. Baseline workflow 46462077201 passed.
- Goal is deterministic English and Nigerian Pidgin bookkeeping drafts with explicit confirmation.
- Plan is a bounded parser, authenticated synthetic conversation state and a no-write dispatcher, followed by focused and release tests.
- Money uses integer kobo. Verified customer selection and explicit references precede financial confirmation. No operational route or ledger mutation.

## Implementation checkpoint

- Code and test commit 055dabb3690437e26b1f067ce82aa0e70dd8b5cb. Resolve the review head with git rev-parse HEAD after any documentation-only update.
- app/conversation/parser.py defines the bounded grammar and uses the existing integer-kobo conversion.
- app/conversation/engine.py checks enrolled route/scope, resolves verified customer IDs, tracks immutable drafts and deduplicates message and confirmation delivery. The fake dispatch has no ledger access.
- tests/test_conversation_engine.py covers the four intents, English and Pidgin patterns, validation, scope, stale confirmations, duplicate delivery and uncertain acknowledgement.
- Focused conversation and financial/recovery suite passed 36 tests in 66.334 s. pip check and tracked release-file checks passed.
- Known limit. State and message receipts are process-local. Live authority and durable replay are future slices.
- Windows full suite passed 365 tests in 419.614 s, including staging browser checks. The stalled first run was stopped.
- Next action. Verify exact-head CI and stop at product-owner and AI-assisted review.
- [Review PR](https://github.com/AgbajiAlexander/kudiledger_AI/pulls?q=is%3Apr+head%3Afeature%2FKLD-008A-synthetic-conversation-engine) and [branch CI](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008A-synthetic-conversation-engine).
