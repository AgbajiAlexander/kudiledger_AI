# KLD-008 context

- Current milestone is KLD-008B Slice 7 on feature/KLD-008B-cross-host-root-recovery.
- Approved baseline 028186322a53928532a424b5cecae0c49771cb88. Exact post-merge workflow 46613092516 passed.
- tests/conversation_cross_host_trust.py verifies the external archive and the pinned two-of-three root transition policy.
- tests/conversation_cross_host_recovery.py supplies the append-only archive, live prefix observer, staged validation and the guarded active-root registry writer.
- tests/conversation_identity.py, tests/conversation_offline_evidence.py and tests/conversation_evidence_export.py carry verified signing epochs through registry and export.
- tests/verify_conversation_evidence.py supports current and explicit historical verification against independent pins. tests/conversation_cross_host_drill.py supports optional manual off-host transfer.
- tests/test_conversation_cross_host_recovery.py covers root replacement, hostile unwitnessed events, rollback, competing approvals, process exits and exact ledger-byte preservation.
- scripts/sandbox_identity_permissions.py adds a distinct local archive UID to the existing Ubuntu check.
- docs/KLD-008B-cross-host-root-recovery.md records protocol, runbook and limits. The local three-process transfer smoke test passed. True independent host administration is NOT VERIFIED.
- A stale set of all stores with no surviving external pin is unprovable. Existing service-incident audit history remains under the original root.
- Final focused suite passed 78 tests in 295.095 s. Full Windows suite passed 427 in 623.279 s, including staging browser. Dependency audit, tracked-file, JavaScript and Git diff checks passed.
- Use git rev-parse HEAD for review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-cross-host-root-recovery) for exact-head CI.
- Stop for independent AI-assisted review and manual product-owner approval. D01-D11 remain open. Operational activation and real onboarding remain NO-GO.
