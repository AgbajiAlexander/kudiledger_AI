# KLD-008 context

- Current milestone is KLD-008B Slice 8 on feature/KLD-008B-multi-admin-archive-recovery.
- Approved baseline 55aa53ae3a51d75e672bd42bba9f22d1dc5f46c9. Exact post-merge workflow 46635653130 passed.
- tests/conversation_archive_restoration.py validates staged backups against surviving pins, retains independent restoration decisions, and signs incident records in the externally authorized root epoch.
- tests/conversation_cross_host_trust.py maintains the two-of-three threshold and supports independently approved disablement of a compromised approver. This invalidates pending approval.
- tests/conversation_sandbox_recovery.py shares the existing incident journal and atomic registry changes. Old signed records are retained. tests/conversation_cross_host_recovery.py freezes root declaration with an unfinished service incident.
- tests/test_conversation_multi_admin_recovery.py exercises archive loss, old and mixed backups, insufficient quorum, concurrent commits, genuine subprocess exits and byte-for-byte financial integrity.
- scripts/sandbox_identity_permissions.py adds three separately assigned local approver UIDs to the Ubuntu drill.
- docs/KLD-008B-multi-admin-archive-recovery.md describes the independent pins, restoration runbook, and optional separately administered drill.
- True independent cross-host enforcement and native Windows UID enforcement remain NOT VERIFIED. The fixture has no approver re-enrollment or automation to replace a missing quorum.
- Focused suite passed 84 tests in 560.244 s. Full Windows suite passed 433 in 952.392 s, including staging browser. Dependency audit, tracked-file, JavaScript and Git diff checks passed.
- Use git rev-parse HEAD for review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-multi-admin-archive-recovery) for exact-head CI.
- Stop for independent AI-assisted technical review and manual product-owner approval. D01-D11 remain open. Operational activation and real onboarding remain NO-GO.
