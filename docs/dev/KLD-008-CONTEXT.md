# KLD-008 context

- Current milestone is KLD-008B Slice 5 on feature/KLD-008B-service-identity-offline-verification.
- Approved baseline 28761b4601da4be61780753aa08881ea1da8dca8. Exact post-merge workflow 46600711100 passed.
- tests/conversation_identity.py holds the root-signed append-only registry, lifecycle verification and public registry reader.
- tests/conversation_evidence_export.py manages signed checkpoint continuity and authorized redacted export. tests/conversation_handoff.py supplies the live case and audit under its authorization snapshot.
- tests/conversation_offline_evidence.py and tests/verify_conversation_evidence.py verify bounded canonical evidence and independently pinned trust without opening a ledger or contacting a service.
- tests/test_conversation_offline_evidence.py covers role failures, rotation, recovery, stale trust, malformed inputs, process exits and financial non-mutation.
- docs/KLD-008B-service-identity-offline-verification.md describes the protocol, CLI and deployment gaps.
- Historical signatures require a trusted witnessed checkpoint. V1 exports redacted acknowledged cases only. Its financial classification is an authenticated report.
- The fixture models separate credentials and interfaces under one OS account. Production still needs independent service administration, protected keys and trust distribution.
- Final focused suite passed 62 tests in 198.434 s. Full Windows suite passed 411 in 645.530 s, including staging browser. Dependency audit, tracked-file, JavaScript and Git diff checks passed.
- Use git rev-parse HEAD for the review SHA and the [branch workflow runs](https://github.com/AgbajiAlexander/kudiledger_AI/actions?query=branch%3Afeature%2FKLD-008B-service-identity-offline-verification) for exact-head CI.
- Stop for AI-assisted review and manual owner approval. D01-D11 remain open. Operational activation and real onboarding remain NO-GO.
