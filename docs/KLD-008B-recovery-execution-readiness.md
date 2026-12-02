# Supervised recovery execution readiness

Slice 11 defines the three-host exercise, the 19 stages, ten permission probes, and governance. Slice 12 checks the public records behind the existing manifest. Use the [Slice 11 operator runbook](KLD-008B-three-host-evidence-acceptance.md) for actual recovery. Keep Stage B NOT_VERIFIED until separately authorized administrators execute the exercise, an independent reviewer verifies provenance, and all required humans sign.

## Read-only host preflight

Each source, archive and witness administrator runs these commands in their own approved sandbox. Compare the output with the exact approved exercise commit and require an empty status. Inspect local ownership and permissions using `stat -- <approved-private-directory> <public-artifact>` on Linux or `Get-Acl -LiteralPath <approved-path>` on Windows. Record the effective authority, storage scope and management-plane ownership with the independent reviewer.

```text
git rev-parse HEAD
git status --porcelain
python -m pip check
python -m tests.run_independent_recovery --help
```

Confirm local role and administrator UUIDs via the separate authenticated roster. C receives the approved trust and manifest digests, anchor, latest acknowledged signoff head and latest retained head through independent custody. Source verifies the canonical SHA-256 of the anchor's signed source identifiers. Archive and witness verify SHA-256 of their exact public DER keys. Do not copy private keys, database files or credentials into the evidence directory. Record actual negative permission observations in a private audit store and export only their public evidence and digests. Inspect shared cloud, hypervisor, filesystem and credential administration separately. A matching UUID or successful machine check cannot establish independent administration.

## Record the supervised exercise

Create canonical JSON with top-level keys `version` (integer 1), `stages` and `probes`. Serialize using the existing `tests.admission_crypto.canonical` function. Object keys in `stages` are the strings 1 through 19. Object keys in `probes` are the ten exact IDs in the Slice 11 runbook.

- Each stage has `id`, `exercise` (the exact exercise UUID), `audit` (nonzero SHA-256 of its separately preserved public audit observation), and `result` (PASS after observing the documented outcome). The audit observation records actor, time, expected and actual result, and acknowledgement. Stage 19 is the pre-signoff evidence handoff.
- Stage 1 additionally has `hosts` keyed by `source`, `archive`, and `witness`. Each entry has `host` (the matching manifest host UUID), `principal` (distinct administrator UUID), `commit`, `anchor` (approved canonical anchor digest), `fingerprint` (source commitment or public-key fingerprint above), and `clean` (true).
- Each probe has `id`, `exercise`, `audit`, `result` (DENIED), `role`, and `principal` (observed UUID). In runbook order the roles are source, source, archive, archive, witness, witness, approver, registry, reviewer, and unauthorized. The cross-approver audit must cover each participating approver. Use its recording approver's UUID in the public record. The verifier checks host principal and approver references against the pinned materials. The independent reviewer authenticates the other actors from the lab roster and reads the actual audit evidence.
- Stage 17 additionally has `before` and `after`. Each has exactly `ledger`, `wal`, `shm`, and `journal` with SHA-256 hex strings or null for absent sidecars. Quiesce the fixture and arrange independent observation before each capture. Hash the ledger and existing sidecars with `sha256sum -- <path>` on Linux or `Get-FileHash -Algorithm SHA256 -LiteralPath <path>` on Windows. Record sidecar absence explicitly. The checks reject appearance, disappearance or changed bytes. Avoid opening the database to make a comparison, since that can alter sidecars.

Calculate each stage and probe digest with `tests.admission_crypto.sha(record)`, which hashes the canonical record. Supply those digests as the Slice 11 observations maps. Build and pin the existing manifest, and complete the existing role-ordered signoff procedure. The observation head covers the records transitively through their digests.

```text
python -m tests.run_independent_recovery review-manifest --report report.json --trust trust.json --trust-sha256 TRUST_PIN --manifest manifest.json --manifest-sha256 MANIFEST_PIN --signoff-head SIGNOFF_PIN --execution-records records.json
```

Before any signoff, use the 64-zero head independently confirmed by the reviewer. Add `--signoffs signoffs.json` once records exist. A legacy inventory-only call remains supported and returns `observation_records: NOT_VERIFIED`. For Slice 12 acceptance require `VERIFIED_AGAINST_MANIFEST`, 19 stages and ten probes. The value VERIFIED_AGAINST_MANIFEST means the public records match the pinned commitments and satisfy the record schema and consistency checks. The CLI validates audit digests as fields and never opens or independently authenticates the referenced audit-observation files. The independent reviewer must retrieve those files, compare their bytes to the recorded digests, and authenticate their provenance and administrative context before accepting any real host-independence claim. Stop the affected operation on missing records, stale pins, unexpected grants, interrupted acknowledgements, conflicting observations, financial checksum changes, or a missing quorum. Preserve original evidence and reconcile the exact predecessor before retrying. Never replace a missing pin with one from the bundle.

Stage B also requires observed administrative separation, review of the denial evidence and four genuine decisions under the Slice 10 governance rules. Verification is limited to the supplied independently authenticated pins. Real-host provenance, live freshness and operational return to service require separate human authorization. Production remains NO_GO.
