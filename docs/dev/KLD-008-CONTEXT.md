# KLD-008 context

- Slice 11 branch feature/KLD-008B-three-host-evidence-acceptance.
- Approved baseline 4fc29c17bcb9761400e69ba33e3af356644f35fd. Exact main workflow 46670399246 passed all three jobs.
- docs/KLD-008B-three-host-evidence-acceptance.md contains the capability matrix, supervised stages, permissions, evidence capture, and approval process.
- tests/run_independent_recovery.py provides build-manifest and review-manifest. tests/conversation_exercise_manifest.py validates externally pinned inventory, finance checks and exact signoff observation commitments.
- The command verifies signed continuity as of independent pins. Stage B requires independently reviewed actual host and operator evidence. Synthetic signatures cannot create human approvals.
- Stage B is NOT_VERIFIED. Human signoffs PENDING. Operational deployment and trader onboarding NO_GO. D01-D11 remain open.
- Review exact-head release workflow before independent AI-assisted review and manual product-owner approval. Do not merge automatically.

- Slice 12 extends review-manifest with --execution-records. See docs/KLD-008B-recovery-execution-readiness.md for host preflight, all 29 records and financial sidecars.
