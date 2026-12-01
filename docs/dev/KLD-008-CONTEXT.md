# KLD-008 context

- Current milestone is KLD-008B Slice 6 on feature/KLD-008B-administered-sandbox-recovery.
- Approved baseline bf3efeefa0bac0fc1ab8db60e3aac3a2a1db5d1c. Exact post-merge workflow 46606912406 passed.
- tests/conversation_trust_envelope.py verifies the separately pinned Ed25519 distribution envelope and tests/verify_conversation_evidence.py supports this trust input.
- tests/conversation_sandbox_recovery.py models coordinated continuity, trust publication, emergency freeze, revocation and separately authorized recovery with signed atomic registry audit.
- tests/conversation_identity.py exposes the existing registry mutation inside the ceremony-owned transaction. There is no second registry.
- tests/conversation_sandbox_signer.py proves process credential capability scope. scripts/sandbox_identity_permissions.py and the Ubuntu workflow run the separate OS UID and filesystem check.
- tests/test_conversation_sandbox_recovery.py covers known-head continuity, stale and corrupted backups, scope, publication conflicts, process exits and ledger byte preservation.
- docs/KLD-008B-sandbox-identity-recovery.md contains the trust ceremony, Linux drill and emergency runbook.
- Native Windows UID enforcement is NOT VERIFIED. The portable Windows process checks share the OS account. The Ubuntu drill covers local discretionary access controls only.
- A shared or malicious host administrator, joint rollback of every retained pin and backup, root rollover and operational activation remain outside the model.
- Final focused suite passed 70 tests in 249.315 s. Full Windows suite passed 419 in 573.889 s, including staging browser. Dependency audit, tracked-file, JavaScript and Git diff checks passed.
- Use git rev-parse HEAD for the review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-administered-sandbox-recovery) for exact-head CI.
- Stop for AI-assisted review and manual owner approval. D01-D11 remain open. Operational activation and real onboarding remain NO-GO.
