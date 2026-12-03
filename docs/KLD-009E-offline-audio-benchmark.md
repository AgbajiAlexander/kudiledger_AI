# KLD-009E offline audio benchmark

The benchmark runs separately from the application. The repository contains an empty corpus inventory and unit tests that create short silence or malformed inputs in disposable directories. No consented speech corpus or local Whisper installation was available for this slice. No model was installed and no audio was downloaded or uploaded. KLD-009C capture, draft interpretation, authentication, confirmation, and ledger recovery keep their existing paths.

## Run the benchmark

From the repository root:

```text
python -m tests.offline_audio_benchmark tests/offline_audio_manifest.json
python -m tests.offline_audio_benchmark tests/offline_audio_manifest.json --format text
python -m unittest tests.test_offline_audio_benchmark
```

Dry-run validates the manifest and audio files and reports validated decoded durations for nonempty corpora. `--provider mock` explicitly enables the KLD-009D fixed sample adapter. It never recognizes the input and produces only simulated financial scores. Other provider values fail. The runner exits nonzero on invalid schema, permissions metadata, digest, file, media, duration or provider. Reports go to standard output and contain no recording bytes or full transcript. Error messages use stable codes and may identify a validated case ID.

## Add an approved local corpus

Keep the manifest and its simple WAV basenames in a private read-only directory outside the repository. Use version 1 JSON with an array of up to 200 cases. Each case needs the following exact fields.

| Fields | Rule |
|---|---|
| `id`, `language`, `reference` | Unique stable ID, `en-NG` or `pcm-NG`, and a human-verified transcript following the existing draft text limit. |
| `file`, `format`, `sha256`, `duration_ms` | Single WAV basename, `audio/wav`, lowercase SHA-256 of the entire file, and verified decoded milliseconds rounded up. |
| `source`, `provenance`, `license_or_consent`, `approval` | Source must be `synthetic` or `licensed`. Other fields are controlled record IDs linking to provenance, license or consent and reviewer approval. A human custodian must check the referenced permissions. The runner validates metadata structure. |
| `scope`, `retention`, `split`, `acoustic` | Scope must be `offline-benchmark`. Retention is `ephemeral` or `approved-local`. Split and acoustic labels are stable IDs such as `holdout` and `market-noise`. |
| `customers` | Case-local map of synthetic customer IDs to display names. Separate maps preserve isolation and allow duplicate display names. |
| `expected` | Exact keys `kind`, `total_kobo`, `paid_kobo`, `amount_kobo`, `customer_name`, `customer_id`, `ready`, `conflicting_payment`. Use null for unavailable fields and integer kobo for known amounts. `ready` means ready for human review. Mark contradictory sale payment details with `conflicting_payment: true`, leave paid null, and set ready false. |

For example, a simple repayment expectation is `{"kind":"repayment","total_kobo":null,"paid_kobo":null,"amount_kobo":501,"customer_name":"Musa","customer_id":"musa","ready":true,"conflicting_payment":false}` with `{"musa":"Musa"}` in the case directory.

The runner reads at most 512 KiB plus one detection byte per file. It verifies the exact file hash, RIFF container and PCM layout, then reads decoded frames with Python's offline WAV decoder. The accepted format is canonical 16-bit mono PCM, 8, 16, 24, 32, 44.1, or 48 kHz, with one format chunk and one data chunk. Files with extra metadata, incomplete frames, inconsistent lengths or durations above 30 seconds fail. The byte cap can make the practical duration lower for higher sampling rates. Symlinks and junctions at audio paths are rejected. Keep the approved input directory immutable during a run. The benchmark makes no recording copies.

## Metrics and findings

Reports aggregate case counts, values, numerators and denominators by language and acoustic condition. Decoded duration is measured from accepted PCM frames. The shipped empty manifest has no measurements. WER, CER, latency, and model throughput remain NOT_MEASURED unless a genuine local adapter is later approved and supplies actual output and timing. The scoring helper computes micro-averaged edit rates from case-folded normalized text, whitespace words, and Unicode characters including spaces. It computes mean model milliseconds and audio seconds per model processing second. The CLI has no real adapter registration.

The financial evaluator reuses the authoritative read-only draft interpreter. It flags wrong kind, exact-kobo mismatches, customer resolution changes, unresolved drafts becoming ready, and contradictory payment details becoming explicit. Findings report expected and observed fields by pseudonymous case ID. Unmatched name spelling has a separate review category. An editable draft remains subject to human confirmation. Reports can still include financial values and name fields, so review and restrict the reports before sharing. Model failures and unavailable measures do not count as successful recognition.

## Proposed KLD-009F gate for owner review

Approve a licensed or synthetic holdout corpus before enabling an isolated offline adapter with pinned code and model weights, disabled network, and a bounded decoder and runtime. No automatic downloads. Measure accuracy, exact kobo and identity, local throughput, and p95 latency by language and acoustic condition. Initial discussion targets are at least 100 independently labelled utterances per supported language, including at least 30 noisy samples and intentional ambiguity cases, zero critical financial errors or false-confirmable drafts on the holdout, and p95 model latency under three seconds on the proposed hardware. Insufficient coverage stays INCONCLUSIVE. These are proposed thresholds for review. They do not authorize real audio use, a pilot or deployment.

Keep raw audio off GitHub and out of CI artifacts and logs. Confirm permission to retain and delete each dataset and remove copies when approval ends. The independent reviewer should inspect consent or licensing, scope, isolation, retention, operator access, and the evidence of user correction and explicit confirmation before any real pilot.

Stage B is NOT_VERIFIED. Operational signoffs are PENDING. Production is NO-GO.
