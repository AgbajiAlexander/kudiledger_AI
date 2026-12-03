# KLD-009G offline speech benchmark

Status is **INCONCLUSIVE**. The checked-in corpus manifest is empty. This milestone supplies a CPU-only CLI experiment. It does not change the web voice demo, the API, transaction confirmation or ledger recovery.

## Asset-free checks

From the repository root, run:

```text
python -m tests.run_local_speech_benchmark tests/offline_audio_manifest.json
python -m tests.run_local_speech_benchmark --probe-python REVIEWED_SYSTEM_PYTHON_VERSION
```

The first command validates manifest metadata without opening audio or starting a worker. The second checks the Linux sandbox without a model, binary or corpus. On a disposable, non-root Linux host, use reviewed system installations of Bubblewrap, util-linux prlimit and Python. Stop if the probe fails. CI tests synthetic WAV fixtures and simulated worker responses. Target-host evidence must come from a separate supervised probe and rehearsal.

## Run with approved local assets

Follow the [readiness and approval procedure](KLD-009F-local-speech-readiness.md) and [corpus format](KLD-009E-offline-audio-benchmark.md). Before using assets, record approval for the exact runtime, weights, purpose and corpus. Verify license or consent, local read-only storage, independent digest custody and retention. Keep application data and credentials off the experiment host. Disconnect host egress and verify local storage excludes remote mounts. Review the native binary and its dependencies, use a CPU-only Whisper.cpp build with its recognition libraries statically linked, and inventory the system libraries and tool versions. The repository neither supplies nor retrieves these resources.

The approval JSON requires exactly these fields. Uppercase values are placeholders.

```json
{
  "version": 1,
  "approval": "APPROVAL_RECORD_ID",
  "runtime_id": "REVIEWED_RUNTIME_ID",
  "python_version": "3.13.18",
  "model_id": "REVIEWED_MODEL_ID",
  "model_sha256": "REVIEWED_WEIGHT_DIGEST",
  "binary_sha256": "REVIEWED_EXECUTABLE_DIGEST",
  "manifest_sha256": "REVIEWED_CORPUS_MANIFEST_DIGEST"
}
```

Supply the approval file's independent SHA-256 pin. The file and digest bind the inputs to the supplied record. Approval, provenance and operator authority must be verified separately.

```text
python -m tests.run_local_speech_benchmark PRIVATE_MANIFEST --execute --approval PRIVATE_APPROVAL --approval-sha256 INDEPENDENT_APPROVAL_DIGEST --recognizer LOCAL_WHISPER_CLI --weights LOCAL_WEIGHTS
```

The launcher checks a separate, loopback-only network namespace, zero effective capabilities, no new privileges and inherited kernel limits before opening WAVs. Every inference worker rechecks isolation and hashes the read-only mounted executable and weights before reading stdin. Its temporary files are on a private 8 MiB tmpfs. The native command uses two CPU threads and no GPU. Hard limits are 4 GiB address space and 30 CPU seconds per process, 1 MiB per file, zero core dumps, and a 45-second parent wall-clock timeout per worker. The address-space limit is per process. The lab custodian should review aggregate host limits and swap independently. The launcher rejects symlinks through the existing local input checks. Verify the directory and file custody remains read-only throughout the run.

The first run supports at most 30 validated PCM WAV cases. Reports include failed worker outcomes, WER and CER for successful transcriptions, per-clip wall time including startup and hash checks, throughput, child peak RSS, and financial accuracy and mismatch counts by language and acoustic condition. Inspect wrong amounts, customer resolution, transaction type and false-confirmable cases. Pidgin prompts use model auto-detection. Treat small batches and any missing coverage as inconclusive. Reports exclude full transcripts and audio but may contain synthetic names and amounts from the mismatch analysis. Review and redact before sharing, keep outputs outside Git and CI, and delete according to the approved retention procedure.

Stage B remains NOT_VERIFIED. Operational signoffs remain PENDING. Production remains NO-GO.
