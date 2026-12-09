import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.staging_preflight import PreflightError, check_gateway_caddy, check_gateway_unit


ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / "deploy/staging"
UNIT = STAGING / "kudiledger-staging-gateway.service"
CADDY = STAGING / "Caddyfile.gateway"


class TestGatewayTemplatePreflight(unittest.TestCase):
    def test_approved_templates(self):
        check_gateway_unit(UNIT)
        check_gateway_caddy(CADDY)

    def test_rejects_systemd_mutations(self):
        cases = (
            ("app.api.hosted:app", "app.api.main:app", "ExecStart"),
            ("--host 127.0.0.1", "--host 0.0.0.0", "ExecStart"),
            ("--host 127.0.0.1 --port 8000", "--uds /tmp/public.sock", "ExecStart"),
            ("--workers 1", "--workers 2", "ExecStart"),
            (" --workers 1", "", "ExecStart"),
            ("User=kudiledger", "User=root", "User"),
            ("Group=kudiledger", "Group=root", "Group"),
            ("EnvironmentFile=/etc/kudiledger/staging.env\n", "", "EnvironmentFile"),
            ("EnvironmentFile=/etc/kudiledger/staging.env",
             "EnvironmentFile=/etc/kudiledger/staging.env\nEnvironmentFile=/tmp/override", "repeated directive"),
            ("ProtectSystem=strict\n", "", "ProtectSystem"),
            ("InaccessiblePaths=/var/backups/kudiledger\n", "", "InaccessiblePaths"),
            ("ReadWritePaths=/var/lib/kudiledger",
             "ReadWritePaths=/var/lib/kudiledger /var/backups/kudiledger", "ReadWritePaths"),
            ("Restart=on-failure", "ExecStartPre=/usr/bin/python /tmp/listener.py\nRestart=on-failure",
             "unsupported or repeated directive"),
            ("User=kudiledger", "User=kudiledger\nUser=root", "repeated directive"),
            ("NoNewPrivileges=yes", "NoNewPrivileges=yes\nEnvironment=ORIGIN_MODE=local", "repeated directive"),
            ("PrivateTmp=yes", "PrivateTmp=no", "PrivateTmp"),
            ("CapabilityBoundingSet=", "CapabilityBoundingSet=CAP_NET_BIND_SERVICE", "CapabilityBoundingSet"),
            ("--workers 1", "--workers " + chr(92) + "\n1", "continuations"),
        )
        original = UNIT.read_text(encoding="ascii")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / UNIT.name
            for before, after, error in cases:
                with self.subTest(before=before, after=after):
                    self.assertIn(before, original)
                    path.write_text(original.replace(before, after, 1), encoding="ascii")
                    with self.assertRaisesRegex(PreflightError, error):
                        check_gateway_unit(path)
            path.write_text(original, encoding="ascii")
            dropins = path.with_name(path.name + ".d")
            dropins.mkdir()
            (dropins / "override.conf").write_text("[Service]\nUser=root\n", encoding="ascii")
            with self.assertRaisesRegex(PreflightError, "adjacent drop-in"):
                check_gateway_unit(path)

    def test_rejects_caddy_mutations(self):
        cases = (
            ("127.0.0.1:8000", "192.0.2.10:8000"),
            ("respond 404", "reverse_proxy 127.0.0.1:8000"),
            ("/health /api/v1/*", "/health /api/v1/* /admin/*"),
            ("respond 404", "file_server"),
            ("\t\t\theader_up -Forwarded\n", ""),
            ("header_up -Forwarded", "header_up X-KudiLedger-Origin synthetic-value"),
            ("reverse_proxy 127.0.0.1:8000 {",
             "reverse_proxy https://127.0.0.1:8000 {\n transport http {\n tls_insecure_skip_verify\n }"),
            ("request_body {", "log\n request_body {"),
            ("respond 404", "import extra.caddy"),
            ("handle @origin {", "handle @origin {}\n handle @origin {"),
            ("{$KUDILEDGER_GATEWAY_SITE}", "http://backend.example.test"),
            ("respond 404", "respond /health 200"),
        )
        original = CADDY.read_text(encoding="ascii")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / CADDY.name
            for before, after in cases:
                with self.subTest(after=after):
                    self.assertIn(before, original)
                    path.write_text(original.replace(before, after, 1), encoding="ascii")
                    with self.assertRaisesRegex(PreflightError, "Caddyfile line"):
                        check_gateway_caddy(path)

    def test_local_cli_identifies_files_and_redacts_rejected_values(self):
        command = [sys.executable, "-B", str(ROOT / "scripts/staging_preflight.py"),
                   "--gateway", "--unit-file", str(UNIT), "--caddy-file"]
        accepted = subprocess.run([*command, str(CADDY)], capture_output=True, text=True, timeout=10)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn(UNIT.name, accepted.stdout)
        self.assertIn(CADDY.name, accepted.stdout)
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "mutated.Caddyfile"
            secret = "synthetic-origin-credential-canary"
            bad.write_text(CADDY.read_text(encoding="ascii") + f"\nimport {secret}\n", encoding="ascii")
            rejected = subprocess.run([*command, str(bad)], capture_output=True, text=True, timeout=10)
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("Caddyfile line", rejected.stderr)
        self.assertNotIn(secret, rejected.stdout + rejected.stderr)
