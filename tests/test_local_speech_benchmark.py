"""Synthetic checks of approval, isolation gating and offline evaluation."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import local_speech_worker as worker
from tests import run_local_speech_benchmark as bench
from tests import test_offline_audio_benchmark as fixtures


class TestSandboxCommand(unittest.TestCase):
    def test_probe_and_inference_preserve_sandbox_controls(self):
        expected = [
            "/usr/bin/prlimit", "--as=4294967296:4294967296", "--cpu=30:30",
            "--fsize=1048576:1048576", "--core=0:0", "--", "/usr/bin/bwrap",
            "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
            "--cap-drop", "ALL", "--clearenv", "--setenv", "HOME", "/tmp",
            "--setenv", "LANG", "C.UTF-8", "--proc", "/proc", "--dev", "/dev",
            "--size", "8388608", "--tmpfs", "/tmp", "--chdir", "/tmp",
            "--ro-bind", "/usr/lib", "/usr/lib", "--ro-bind", "/usr/bin/python3", "/usr/bin/python3",
            "--ro-bind", str(bench.Path(bench.__file__).with_name("local_speech_worker.py")), "/worker.py",
            "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
        ]
        worker_args = ["--", "/usr/bin/python3", "-I", "-S", "-B", "/worker.py"]
        with patch.object(os, "readlink", return_value="net:[123]"), \
                patch.object(bench.Path, "exists", return_value=True):
            probe = bench.sandbox_command("3.12.3")
            inference = bench.sandbox_command("3.12.3", "/local/cli", "/local/model", ("cli-pin", "model-pin"), "en")
        self.assertEqual(probe, [*expected, *worker_args, "probe", "net:[123]", "3.12.3"])
        self.assertEqual(inference, [
            *expected, "--ro-bind", "/local/cli", "/recognizer", "--ro-bind", "/local/model", "/weights.bin",
            *worker_args, "infer", "net:[123]", "3.12.3", "cli-pin", "model-pin", "en",
        ])


class TestLocalSpeechBenchmark(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TestOfflineAudioBenchmark()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.manifest = self.fixture.manifest
        self.weights = self.fixture.root / "weights.bin"
        self.binary = self.fixture.root / "recognizer"
        self.approval = self.fixture.root / "approval.json"
        self.weights.write_bytes(b"test-weight-fixture")
        self.binary.write_bytes(b"test-binary-fixture")
        self.plan = {
            "version": 1, "approval": "unit-test", "model_id": "test-model", "runtime_id": "test-runtime",
            "python_version": sys.version.split()[0], "model_sha256": self.digest(self.weights),
            "binary_sha256": self.digest(self.binary), "manifest_sha256": self.digest(self.manifest),
        }
        self.approval.write_text(json.dumps(self.plan), encoding="utf-8")
        self.pin = self.digest(self.approval)

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def evaluate(self):
        with patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", return_value=1000, create=True), \
                patch.object(os, "access", return_value=True):
            return bench.evaluate_approved(self.manifest, self.approval, self.pin, self.binary, self.weights)

    def test_default_reads_metadata_only(self):
        self.fixture.wav.unlink()
        stdout = io.StringIO()
        with redirect_stdout(stdout), patch.object(bench, "worker_response", side_effect=AssertionError):
            self.assertEqual(bench.main([str(self.manifest)]), 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["adapter"], "DISABLED")
        self.assertEqual(report["manifest_cases"], 1)
        self.assertTrue(all(item["value"] == "NOT_MEASURED" for item in report["summary"]["audio"].values()))

    def test_probe_accepts_no_assets(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.object(bench, "require_linux"), \
                patch.object(bench, "verify_isolation", return_value={"status": "ISOLATED"}) as probe, \
                patch.object(bench, "read_manifest", side_effect=AssertionError):
            self.assertEqual(bench.main(["--probe-python", "3.13.18"]), 0)
            self.assertEqual(bench.main(["--probe-python", "3.13.18", str(self.manifest)]), 1)
        probe.assert_called_once_with("3.13.18")
        self.assertEqual(json.loads(stdout.getvalue()), {"status": "ISOLATED"})
        self.assertEqual(stderr.getvalue().strip(), "PROBE_ACCEPTS_NO_ASSETS")

    def test_execute_requires_resources(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(bench.main([str(self.manifest), "--execute"]), 1)
        self.assertEqual(stderr.getvalue().strip(), "APPROVED_RESOURCES_REQUIRED")

    def test_unsupported_host_cannot_read_corpus(self):
        with patch.object(sys, "platform", "win32"), patch.object(bench, "read_manifest") as read:
            with self.assertRaisesRegex(bench.BenchmarkError, "ISOLATED_LINUX_RUNTIME_UNAVAILABLE"):
                bench.evaluate_approved(self.manifest, self.approval, self.pin, self.binary, self.weights)
            read.assert_not_called()

    def test_changed_approval_model_binary_or_corpus_block_audio(self):
        with patch.object(bench, "read_audio") as audio, patch.object(bench, "verify_isolation"):
            for path, code in (
                (self.approval, "APPROVAL_PIN_MISMATCH"), (self.weights, "MODEL_HASH_MISMATCH"),
                (self.binary, "RECOGNIZER_PIN_MISMATCH"), (self.manifest, "MANIFEST_HASH_MISMATCH"),
            ):
                with self.subTest(code=code):
                    original = path.read_bytes()
                    path.write_bytes(original + b" ")
                    with self.assertRaisesRegex(bench.BenchmarkError, code):
                        self.evaluate()
                    path.write_bytes(original)
            audio.assert_not_called()

    def test_failed_probe_never_reads_audio(self):
        with patch.object(bench, "sandbox_command"), patch.object(bench, "worker_response",
                                                                return_value={"status": "NETWORK_ISOLATION_FAILED"}), \
                patch.object(bench, "read_audio") as read:
            with self.assertRaisesRegex(bench.BenchmarkError, "NETWORK_ISOLATION_UNVERIFIED"):
                self.evaluate()
            read.assert_not_called()

    def test_isolated_fixture_reports_financial_errors_without_database_access(self):
        probe = {"status": "ISOLATED", "network": "PRIVATE_LOOPBACK_ONLY", "limits": worker.LIMITS}
        fake = {"status": "OK", "text": "Sold goods worth 6.02 to Moosa on credit\n", "peak_rss_bytes": 1024}
        with patch.object(bench, "sandbox_command", return_value=["fixture"]), \
                patch.object(bench, "worker_response", side_effect=[probe, fake]) as run, \
                patch("sqlite3.connect", side_effect=AssertionError):
            report = self.evaluate()
        self.assertEqual(run.call_args_list[0].args, (["fixture"],))
        self.assertEqual(run.call_args_list[1].args, (["fixture"], self.fixture.audio))
        risks = {finding["risk"] for finding in report["cases"][0]["findings"]}
        self.assertTrue({"WRONG_TRANSACTION_TYPE", "WRONG_AMOUNT", "WRONG_CUSTOMER_RESOLUTION"} <= risks)
        self.assertNotIn(fake["text"].strip(), json.dumps(report))
        self.assertEqual(report["summary"]["failure_rate"]["value"], 0)
        self.assertEqual(report["summary"]["audio"]["wer"]["denominator"], 4)
        self.assertEqual(report["by_language_acoustic"][0]["peak_rss_bytes"]["maximum"], 1024)

    def test_invalid_worker_output_does_not_score(self):
        probe = {"status": "ISOLATED", "network": "PRIVATE_LOOPBACK_ONLY", "limits": worker.LIMITS}
        malformed = {"status": "OK", "text": ["Musa"], "peak_rss_bytes": 1024}
        with patch.object(bench, "sandbox_command"), patch.object(bench, "worker_response",
                                                                 side_effect=[probe, malformed]):
            report = self.evaluate()
        self.assertEqual(report["cases"][0]["worker_status"], "INVALID_MODEL_OUTPUT")
        self.assertEqual(report["summary"]["failure_rate"]["value"], 1)
        self.assertEqual(report["summary"]["audio"]["wer"]["value"], "NOT_MEASURED")

    def test_timed_out_process_group_is_killed_and_reaped(self):
        command = ["fixture"]
        process = Mock(pid=12345)
        process.communicate.side_effect = [subprocess.TimeoutExpired(command, bench.WALL_SECONDS), (None, None)]
        with tempfile.TemporaryFile() as buffer, \
                patch.object(os, "MFD_CLOEXEC", 1, create=True), \
                patch.object(os, "memfd_create", return_value=os.dup(buffer.fileno()), create=True), \
                patch.object(os, "killpg", create=True) as kill, \
                patch.object(bench.signal, "SIGKILL", 9, create=True), \
                patch.object(subprocess, "Popen") as launch:
            launch.return_value.__enter__.return_value = process
            self.assertEqual(bench.worker_response(command, b"fixture"), {"status": "WORKER_TIMEOUT"})
        kill.assert_called_once_with(process.pid, 9)
        self.assertTrue(launch.call_args.kwargs["start_new_session"])
        self.assertEqual(process.communicate.call_count, 2)

    def test_unapproved_or_missing_corpus_cannot_start_inference(self):
        with patch.object(bench, "verify_isolation"), patch.object(bench.LocalSpeechAdapter, "recognize") as infer:
            self.fixture.wav.unlink()
            with self.assertRaisesRegex(bench.BenchmarkError, "AUDIO_MISSING"):
                self.evaluate()
            self.fixture.case["approval"] = ""
            self.fixture.write_manifest()
            self.plan["manifest_sha256"] = self.digest(self.manifest)
            self.approval.write_text(json.dumps(self.plan), encoding="utf-8")
            self.pin = self.digest(self.approval)
            with self.assertRaisesRegex(bench.BenchmarkError, "INVALID_PROVENANCE"):
                self.evaluate()
            infer.assert_not_called()

    def test_network_failures_propagate_through_cli_and_inference(self):
        from app.conversation.transcription import TranscriptionRequest, TranscriptionStatus

        request = TranscriptionRequest(self.fixture.audio, "audio/wav", 10, "en-NG")
        adapter = bench.LocalSpeechAdapter(self.plan, self.binary, self.weights)
        for code in ("NETWORK_NAMESPACE_NOT_SEPARATE", "NETWORK_UNEXPECTED_INTERFACE"):
            with self.subTest(code=code), patch.object(bench, "require_linux"), \
                    patch.object(bench, "sandbox_command"), \
                    patch.object(bench, "worker_response", return_value={"status": code}), \
                    patch("sqlite3.connect", side_effect=AssertionError), \
                    redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(bench.main(["--probe-python", "3.12.3"]), 1)
                self.assertEqual(stderr.getvalue(), code + "\n")
                self.assertEqual(stdout.getvalue(), "")
                result, status, peak = adapter.recognize(request)
                self.assertEqual(result.status, TranscriptionStatus.TRANSCRIPTION_FAILED)
                self.assertEqual(status, code)
                self.assertIsNone(result.text)
                self.assertIsNone(peak)

    def test_incomplete_isolation_report_still_fails_closed(self):
        with patch.object(bench, "sandbox_command"), patch.object(
                bench, "worker_response", return_value={"status": "ISOLATED"}):
            with self.assertRaisesRegex(bench.BenchmarkError, "^NETWORK_ISOLATION_UNVERIFIED$"):
                bench.verify_isolation("3.12.3")

    def test_kernel_checks_reject_unsafe_network_runtime_privileges_and_limits(self):
        runtime = sys.version.split()[0]
        resource = SimpleNamespace(**{"RLIMIT_" + name.upper(): name for name in worker.LIMITS})
        resource.getrlimit = Mock(side_effect=lambda name: (worker.LIMITS[name],) * 2)
        header = (
            "Inter-| Receive | Transmit\n"
            " face |bytes packets errs drop fifo frame compressed multicast"
            "|bytes packets errs drop fifo colls carrier compressed\n"
        )
        counters = " ".join(["0"] * 16)
        loopback = f" lo: {counters}\n"
        files = {"/proc/net/dev": header + loopback, "/proc/self/status": "NoNewPrivs: 1\nCapEff: 0"}

        def read(path, **_):
            if path.as_posix() not in files:
                raise FileNotFoundError
            return files[path.as_posix()]

        with patch.dict(sys.modules, {"resource": resource}), \
                patch.object(worker.Path, "read_text", autospec=True, side_effect=read) as read_file, \
                patch.object(worker.os, "readlink", return_value="worker-network"):
            with self.assertRaisesRegex(worker.WorkerError, "^RUNTIME_PIN_MISMATCH$"):
                worker.isolation("host-network", "0.0.0")
            with self.assertRaisesRegex(worker.WorkerError, "^NETWORK_NAMESPACE_NOT_SEPARATE$"):
                worker.isolation("worker-network", runtime)
            read_file.assert_not_called()
            files["/proc/net/dev"] += f" example0: {counters}\n"
            with self.assertRaisesRegex(worker.WorkerError, "^NETWORK_UNEXPECTED_INTERFACE$"):
                worker.isolation("host-network", runtime)
            for invalid in ("", header, header + " lo: 0", header + loopback * 2):
                with self.subTest(invalid=invalid):
                    files["/proc/net/dev"] = invalid
                    with self.assertRaisesRegex(worker.WorkerError, "^NETWORK_ISOLATION_FAILED$"):
                        worker.isolation("host-network", runtime)
            del files["/proc/net/dev"]
            with patch.object(sys, "argv", ["worker.py", "probe", "host-network", runtime]), \
                    redirect_stdout(io.StringIO()) as stdout:
                worker.main()
            self.assertEqual(json.loads(stdout.getvalue()), {"status": "WORKER_RESOURCE_ERROR"})
            resource.getrlimit.assert_not_called()

            files["/proc/net/dev"] = header + loopback
            for unsafe in ("NoNewPrivs: 0\nCapEff: 0", "NoNewPrivs: 1\nCapEff: 1"):
                files["/proc/self/status"] = unsafe
                with self.assertRaisesRegex(worker.WorkerError, "^WORKER_PRIVILEGES_UNSAFE$"):
                    worker.isolation("host-network", runtime)
            resource.getrlimit.assert_not_called()
            files["/proc/self/status"] = "NoNewPrivs: 1\nCapEff: 0"
            worker.isolation("host-network", runtime)
            self.assertEqual({call.args[0] for call in resource.getrlimit.call_args_list}, set(worker.LIMITS))
            resource.getrlimit.side_effect = None
            resource.getrlimit.return_value = (-1, -1)
            with self.assertRaisesRegex(worker.WorkerError, "^RESOURCE_LIMIT_UNVERIFIED$"):
                worker.isolation("host-network", runtime)


if __name__ == "__main__":
    unittest.main()
