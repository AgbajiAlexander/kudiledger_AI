# KLD-009F local speech evaluation readiness

This slice inventories resources and validates candidate inputs. The real transcription adapter remains disabled. Transcript scoring and WAV validation reuse the [offline benchmark](KLD-009E-offline-audio-benchmark.md) and [provider-neutral contract](KLD-009D-transcription-feasibility.md). Application, microphone, authentication, recovery, and ledger paths keep their existing behavior.

## Read-only preflight

From the repository root:

```text
python -m tests.local_speech_readiness
python -m tests.local_speech_readiness --manifest PATH_TO_APPROVED_LOCAL_MANIFEST
python -m tests.local_speech_readiness --manifest PATH_TO_APPROVED_LOCAL_MANIFEST --model-file LOCAL_WEIGHT_FILE --model-id PINNED_MODEL_ID --model-sha256 APPROVED_SHA256
```

The first command uses the empty checked-in manifest. The optional arguments verify local files without loading a model. Supply outputs only after review for sensitive details. The readiness command reports the current execution host, module discoverability, FFmpeg and GPU tool presence on PATH, free disk, local weight hash status and validated corpus counts. Module presence does not establish usable dependencies. GPU tools are not executed. The command refuses linked inputs and Windows network drives and UNC paths. Use only independently checked local, read-only storage. On POSIX, a path can refer to a remote mount even when it appears local. Verify the mounts and remove network access before pointing the command at approved assets.

### Evaluation environment observed

The current Codex Windows execution host reported AMD64, Python 3.13.12, 16 GiB installed RAM, and approximately 220 GiB free on the workspace volume. Read-only hardware inventory identified an Intel Core i7-1165G7 with 4 cores and 8 logical processors and Intel Iris Xe integrated graphics. GPU memory and usable accelerator capacity were not verified. This snapshot describes the execution host only. FFmpeg, ffprobe and nvidia-smi were absent from PATH. Whisper, faster-whisper and PyTorch were not discoverable in the project environment. No pinned approved weights were supplied. The checked-in manifest has zero validated cases. Hardware outside this workspace and unprovided files remain unverified.

## Acquire and approve resources

| Owner | Evidence required before use |
|---|---|
| Product owner and privacy reviewer | Approve the local benchmark purpose, corpus source, license or consent, access list, retention end date, deletion procedure, and intended language and acoustic coverage. Any spoken names or transaction details must be synthetic. Merchant or bystander recordings require separate authorization and documented consent. |
| Corpus custodian | Propose licensed or explicitly authorized synthetic speech and record provenance. Use disjoint speakers or synthesis voices across development and holdout. Obtain human-reviewed reference transcripts and gold transaction meanings. Verify language and noise labels, the WAV checksum and decoded duration. Keep audio and identifying material outside Git and CI. |
| Lab custodian | Propose a Whisper-compatible model and exact code revision. Record independently verified artifact digests, license, serialization format, dependency lock, and target driver and hardware. No installation or download until approved. |
| Independent security reviewer | Verify rights and release conditions, OS egress denial, privilege and mount boundaries, model-pin provenance, and evidence retention. A valid manifest or weight digest confirms integrity within the supplied inputs. It does not authenticate approval. |

Acquire candidate audio only after review, then validate it with the KLD-009E manifest. Keep untouched holdout cases across Nigerian English and selected Pidgin, quiet and noisy settings, amounts, names and conflicting payments. Preserve reference notes and approvals in separate access-controlled custody. Delete working copies and verify disposal when retention ends. Publish only approved redacted results.

## Future isolated adapter design

- Implement the existing `Transcriber` interface in a dedicated low-privilege worker. Pin the reviewed runtime and model identity and require an independently obtained SHA-256 before deserialization. Use a reviewed weight format without arbitrary code loading. Pass the explicit verified file path to the loader. Disable caches that can fetch or resolve model names remotely.
- Mount the reviewed model and approved PCM WAV inputs read-only in a disposable sandbox. Deny all network egress at the OS boundary and independently verify the denial before any actual audio is read by the worker. Give the worker writable access only to its approved ephemeral directory. Exclude credentials, application mounts, ledger files, and business endpoints.
- Reuse the bounded KLD-009E decoder. Bound CPU, memory, accelerator allocation, output size, and process-tree lifetime outside the model. Start with a proposed 30-second worker timeout per clip and a proposed 4 GiB host-memory limit for a small model. These are test budgets subject to host-specific review. On timeout, kill the worker process tree and discard partial outputs. Check enclosure and resource limits with synthetic fixtures before enabling actual inference.
- Return typed status and bounded normalized text only. Keep raw audio and personal transcripts out of logs and CI. Treat worker failure and empty text as failures with explicit denominators. Pass candidate text to the existing read-only draft scorer. Track unresolved errors, editable field mismatches, seemingly valid but incorrect drafts, and subsequent human corrections as separate observations. This benchmark never records actual financial confirmation or a financial transaction.

## Measurement and review

Readiness is INCONCLUSIVE. With no approved corpus, runtime or pinned weights, WER, CER, exact kobo, type, identity, ambiguity rejection, false-confirmable rate, latency, throughput, peak memory and failure rate are all NOT_MEASURED. The existing synthetic regressions exercise altered amount, wrong customer, and wrong kind detection. Those fixtures do not establish an error rate for real recognition.

Propose at least 100 independently reviewed holdout cases per language, including 30 noisy cases per language, plus explicit ambiguous and duplicate-name cases. Report counts and denominators separately by language and acoustic condition. Before any pilot, require product-owner and independent review of proposed gates such as zero observed critical financial or customer-assignment errors, zero falsely ready ambiguous cases, and p95 latency below three seconds on the selected host. Agree language-specific WER/CER criteria after measuring genuine representative audio. Keep an inconclusive decision when coverage or approval is missing. No benchmark overrides trader review and explicit financial confirmation.

Stage B remains NOT_VERIFIED. Operational signoffs remain PENDING. Production remains NO-GO.
