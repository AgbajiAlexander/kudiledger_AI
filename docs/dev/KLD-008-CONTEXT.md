# KLD-008 context

- Current milestone is KLD-008B Slice 2 on feature/KLD-008B-authorized-conversation-ledger.
- Approved baseline 90b94e1fd9d9803169b387fee7b0758bb370e836. Post-merge workflow 46480153107 passed on that SHA.
- Tests-only conversation-ledger adapter in tests/conversation_ledger_harness.py, integration scenarios in tests/test_conversation_ledger.py.
- app/conversation/durable.py rechecks disclosure and lets the isolated harness use its dispatcher.
- app/api/branch_writes.py shares the authorized mutation and evidence path with the isolated harness.
- docs/KLD-008B-authorized-conversation-ledger.md records trust, issuance, failure windows and restore limits.
- Binding and posting marker commit before the financial attempt. Recovery verifies ledger evidence read-only and never reposts.
- Expenses return NEEDS_DETAILS for missing description. No mounts, production writes, migrations or activation.
- Paired restore uses externally supplied latest synthetic evidence and current live permissions. Production custody and retention remain open.
- Focused suite passed 64 tests in 134.095 s. Dependency, tracked-file and JavaScript checks passed.
- Use git rev-parse HEAD for the exact review SHA. The [feature branch runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-authorized-conversation-ledger) contain exact-head full suite and staging browser evidence.
- Next action after CI is product-owner and AI-assisted technical review. D01-D11 remain open.
