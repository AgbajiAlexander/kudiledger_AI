# KLD-008 context

- Current milestone is KLD-008B Slice 3 on feature/KLD-008B-expenses-supervised-reconciliation.
- Approved baseline 8a4bff24a47848311c725b10f4605f2ad9f6e2ab. Exact post-merge workflow 46489332667 passed.
- app/conversation/parser.py and engine.py require explicit description, exact kobo and reference. Expenses require confirm with the current immutable commitment.
- tests/conversation_ledger_harness.py posts through existing protected branch-write and retained replay mechanisms.
- tests/conversation_investigation_harness.py provides explicitly scoped, expiring grants, read-only evidence verification, and append-only, idempotent decisions.
- tests/test_conversation_engine.py and tests/test_conversation_ledger.py cover description, revision safety, authorization, process exits, concurrent reviewers and checkpoint continuity.
- docs/KLD-008B-expense-reconciliation.md records design and verification.
- The ledger effect and exact reservation link commit together. Conversation review and the financial writer remain separate. Missing evidence stays unknown and no investigation can reopen posting.
- Restored inspection requires paired latest trusted synthetic evidence and current case/branch authority. Operating custody and retention remain open.
- Focused tests passed 62 in 147.460 s. Full Windows suite passed 396 in 523.144 s, including staging browser. Dependency audit, tracked-file and JavaScript checks passed.
- Use git rev-parse HEAD for review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-expenses-supervised-reconciliation) for exact-head CI.
- Stop for AI-assisted technical review and manual product-owner decision after the release gate. D01-D11 remain open. No new routes, operational migrations or activation.
