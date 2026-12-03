"""The synthetic voice controls are opt-in and limited to a local demo."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.main import create_app


class TestVoiceDemoPolicy(unittest.TestCase):
    def test_voice_demo_policy_is_explicit_and_loopback_only(self):
        with tempfile.TemporaryDirectory() as folder:
            for flag, secure, client, url, enabled in (
                ("0", False, "127.0.0.1", "http://localhost", False),
                ("1", False, "127.0.0.1", "http://localhost", True),
                ("1", False, "192.0.2.5", "http://localhost", False),
                ("1", False, "127.0.0.1", "http://public.example.test", False),
                ("1", True, "127.0.0.1", "https://localhost", False),
            ):
                with self.subTest(flag=flag, secure=secure, client=client, url=url):
                    with patch.dict(os.environ, {"KUDILEDGER_VOICE_DEMO": flag,
                                                 "KUDILEDGER_ORIGIN_MODE": "direct" if secure else "local"}):
                        app = create_app(Path(folder) / "voice.sqlite", require_https=secure)
                    with TestClient(app, base_url=url, client=(client, 12345)) as browser:
                        result = browser.get("/app")
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual('id="voice-demo" data-enabled hidden' in result.text, enabled)
                    self.assertEqual(result.headers["Permissions-Policy"],
                                     "microphone=(self)" if enabled else "microphone=()")
                    self.assertIn("connect-src 'self'", result.headers["Content-Security-Policy"])
