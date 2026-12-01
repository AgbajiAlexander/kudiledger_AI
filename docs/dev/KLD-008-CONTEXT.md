# KLD-008 context

- Current milestone is KLD-008B Slice 9 on feature/KLD-008B-independent-recovery-drill.
- Approved baseline bf6bed55fb8b00afe62f2a26a077e96a6feba500. Exact post-merge workflow 46650258382 passed.
- tests/conversation_independent_retention.py appends separately signed receipts over accepted archive, audit, registry, witness, custody, epoch and eligible approver commitments.
- tests/run_independent_recovery.py supplies bounded operator CLI commands for off-host retention, restoration evidence and exact-claim quorum checks.
- tests/conversation_recovery_exercise.py drives the actual synthetic recovery path and emits a canonical redacted report with accepted evidence references.
- tests/conversation_cross_host_drill.py accepts externally generated approver public keys for the optional split-host transport configuration.
- tests/test_conversation_independent_recovery.py covers retention process exits, stale pins, portable restoration, unavailable approvers and byte-for-byte ledger integrity.
- docs/KLD-008B-independent-recovery-exercise.md documents role setup, manual transfer, incident escalation and product-owner signoff.
- Independent cross-host enforcement and native Windows UID enforcement are NOT VERIFIED. Ubuntu runs the existing local UID check separately.
- Existing two-of-three quorum, root epochs and source financial authorization remain unchanged. Permanent quorum loss requires separately approved governance.
- Focused suite passed 89 tests in 438.083 s. Full Windows release suite passed 438 in 803.101 s, including staging browser. Dependency, tracked-file, JavaScript and Git diff checks passed.
- Use git rev-parse HEAD for review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-independent-recovery-drill) for exact-head CI.
- Stop for independent AI-assisted review and manual product-owner approval. D01-D11 remain open. Operational activation and real onboarding remain NO-GO.
