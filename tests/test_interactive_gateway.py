import datetime as dt
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.operations.staging import check_health
from app.services.account_mail import AccountMail
from app.services.reports import LAGOS
from app.services.telemetry import StagingLedger
from tests.test_dashboard_recovery import find_chromium
from tests.test_tls_staging import find_openssl, shutdown, wait_for


ROOT = Path(__file__).resolve().parents[1]


class TestOriginMode(unittest.TestCase):
    def test_rejects_ambiguous_or_conflicting_modes_before_database_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "must-not-exist.sqlite"
            cases = (
                (None, "", True, "Set KUDILEDGER_ORIGIN_MODE"),
                ("invalid", "", True, "Set KUDILEDGER_ORIGIN_MODE"),
                ("local", "", True, "Local origin mode"),
                ("local", "a" * 32, False, "An origin credential requires gateway mode"),
                ("direct", "", False, "Direct origin mode"),
                ("direct", "a" * 32, True, "An origin credential requires gateway mode"),
                ("gateway", "", True, "Gateway mode requires HTTPS"),
                ("gateway", "short+invalid", True, "Gateway mode requires HTTPS"),
                ("gateway", "a" * 32, False, "Gateway mode requires HTTPS"),
            )
            for mode, secret, https, message in cases:
                with self.subTest(mode=mode, https=https), patch.dict(os.environ, {
                    "KUDILEDGER_ORIGIN_SECRET": secret,
                }):
                    if mode is None:
                        os.environ.pop("KUDILEDGER_ORIGIN_MODE", None)
                    else:
                        os.environ["KUDILEDGER_ORIGIN_MODE"] = mode
                    with self.assertRaisesRegex(ValueError, message):
                        create_app(database, require_https=https)
                    self.assertFalse(database.exists())

    def test_hosted_entry_rejects_missing_and_conflicting_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "hosted.sqlite"
            scrubbed = {key: value for key, value in os.environ.items() if not key.startswith("KUDILEDGER_")}
            for settings, message in (
                ({}, "requires explicit gateway mode"),
                ({"KUDILEDGER_ORIGIN_MODE": "local", "KUDILEDGER_REQUIRE_HTTPS": "1"}, "requires explicit gateway mode"),
                ({"KUDILEDGER_ORIGIN_MODE": "direct", "KUDILEDGER_REQUIRE_HTTPS": "1"}, "requires explicit gateway mode"),
                ({"KUDILEDGER_ORIGIN_MODE": "gateway", "KUDILEDGER_REQUIRE_HTTPS": "0"}, "requires explicit gateway mode"),
                ({"KUDILEDGER_ORIGIN_MODE": "gateway", "KUDILEDGER_REQUIRE_HTTPS": "1"},
                 "requires HTTPS enforcement and a valid origin credential"),
                ({"KUDILEDGER_ORIGIN_MODE": "gateway", "KUDILEDGER_REQUIRE_HTTPS": "1",
                  "KUDILEDGER_ORIGIN_SECRET": "short+invalid"}, "requires HTTPS enforcement and a valid origin credential"),
            ):
                with self.subTest(settings=settings):
                    result = subprocess.run([sys.executable, "-B", "-c", "import app.api.hosted"],
                                            env={**scrubbed, **settings, "KUDILEDGER_DB": str(database)},
                                            cwd=ROOT, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)
                    self.assertFalse(database.exists())

            result = subprocess.run(
                [sys.executable, "-B", "-c",
                 "from fastapi.testclient import TestClient; from app.api.hosted import app; "
                 "from app.api import main; assert 'app' not in vars(main); "
                 "assert TestClient(app, base_url='https://origin.test').get('/app').status_code == 403"],
                env={**scrubbed, "KUDILEDGER_DB": str(database), "KUDILEDGER_ORIGIN_MODE": "gateway",
                     "KUDILEDGER_REQUIRE_HTTPS": "1", "KUDILEDGER_ORIGIN_SECRET": secrets.token_urlsafe(32)},
                cwd=ROOT, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_hosted_entry_after_local_app_initialization(self):
        script = """
import os
import sys
from pathlib import Path
from fastapi.testclient import TestClient
from app.api import main

local_app = main.app
with TestClient(local_app) as client:
    assert client.get('/app').status_code == 200

database = Path(sys.argv[1])
os.environ.update(KUDILEDGER_DB=str(database), KUDILEDGER_ORIGIN_MODE='gateway',
                  KUDILEDGER_REQUIRE_HTTPS='1')
secret = os.environ.pop('TEST_HOSTED_SECRET', None)
if secret is None:
    try:
        import app.api.hosted
    except ValueError as error:
        assert 'valid origin credential' in str(error), error
    else:
        raise AssertionError('Hosted startup accepted a missing origin credential')
    assert not database.exists()
else:
    os.environ['KUDILEDGER_ORIGIN_SECRET'] = secret
    from app.api.hosted import app
    from app.services.telemetry import StagingLedger
    assert app is not local_app
    ledger = StagingLedger(database)
    ledger.register_owner('Synthetic Store', 'owner@example.test', 'synthetic-password-1')
    other = ledger.register_owner('Other Store', 'other@example.test', 'synthetic-password-2')['business_id']
    headers = {'x-kudiledger-origin': secret}
    with TestClient(app, base_url='https://origin.test') as client:
        assert client.get('/openapi.json').status_code == 403
        assert client.get('/openapi.json', headers={'x-kudiledger-origin': 'wrong'}).status_code == 403
        assert client.get('/api/v1/auth/businesses', headers=headers).status_code == 401
        login = client.post('/api/v1/auth/login', headers=headers,
                            json={'email': 'owner@example.test', 'password': 'synthetic-password-1'})
        assert login.status_code == 200, login.text
        bearer = {**headers, 'authorization': 'Bearer ' + login.json()['access_token']}
        assert client.get('/api/v1/auth/businesses', headers=bearer).status_code == 200
        assert client.get(f'/api/v1/businesses/{other}/customers', headers=bearer).status_code == 403
"""
        scrubbed = {key: value for key, value in os.environ.items()
                    if not key.startswith("KUDILEDGER_") and key != "TEST_HOSTED_SECRET"}
        for secret in (None, secrets.token_urlsafe(32)):
            with self.subTest(configured=secret is not None), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                env = {**scrubbed, "KUDILEDGER_DB": str(root / "local.sqlite")}
                if secret is not None:
                    env["TEST_HOSTED_SECRET"] = secret
                result = subprocess.run(
                    [sys.executable, "-B", "-c", script, str(root / "hosted.sqlite")],
                    env=env, cwd=ROOT, capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_wrong_missing_duplicate_and_non_ascii_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            secret = secrets.token_urlsafe(32)
            with patch.dict(os.environ, {"KUDILEDGER_ORIGIN_MODE": "gateway", "KUDILEDGER_ORIGIN_SECRET": secret}):
                server = create_app(Path(folder) / "origin.sqlite", require_https=True)
            with TestClient(server, base_url="https://origin.test") as client:
                for headers in (
                    [], [("x-kudiledger-origin", "wrong")],
                    [("x-kudiledger-origin", secret), ("x-kudiledger-origin", secret)],
                    [(b"x-kudiledger-origin", b"\xff")],
                ):
                    result = client.get("/api/v1/auth/businesses", headers=headers)
                    self.assertEqual(result.status_code, 403)
                    self.assertEqual(result.headers["cache-control"], "no-store")
                    self.assertNotIn(secret, result.text)
                self.assertEqual(client.get("/api/v1/auth/businesses",
                                            headers={"x-kudiledger-origin": secret}).status_code, 401)


class TestGatewayBookkeeping(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node") and find_openssl(), "Node and OpenSSL required for loopback gateway TLS")
    def test_packaged_dashboard_and_exact_ledger_after_lost_response(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as cleanup:
            root = Path(folder)
            package = root / "project"
            subprocess.run(["node", str(ROOT / "deploy/vercel-interactive/package.mjs"), str(package)],
                           check=True, timeout=10)
            key, cert = root / "key.pem", root / "cert.pem"
            subprocess.run(
                [find_openssl(), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                 "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                 "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True, timeout=15,
            )
            ledger = StagingLedger(root / "ledger.sqlite")
            email, password = "musa-owner@example.test", secrets.token_urlsafe(24)
            business = ledger.register_owner("KudiLedger Demo Provision Store", email, password)["business_id"]
            other = ledger.register_owner("Other Synthetic Business", "other@example.test", password)["business_id"]
            secret = secrets.token_urlsafe(32)
            outbox = root / "mail"
            outbox.mkdir()
            mail = AccountMail(mode="capture", origin="https://dashboard.example.test", directory=outbox)
            with patch.dict(os.environ, {"KUDILEDGER_ORIGIN_MODE": "gateway", "KUDILEDGER_ORIGIN_SECRET": secret}):
                app = create_app(ledger.database_path, require_https=True, account_mail=mail)

            submissions = []
            dropped = []

            async def interrupt_first_submit(scope, receive, send):
                if scope["type"] != "http" or not scope["path"].endswith("/submit"):
                    return await app(scope, receive, send)

                submissions.append(scope["path"])
                if len(submissions) != 1:
                    return await app(scope, receive, send)

                async def lose_body(message):
                    if message["type"] == "http.response.start":
                        self.assertEqual(message["status"], 200)
                    elif message["type"] == "http.response.body":
                        dropped.append(True)
                        # Uvicorn closes this connection after the transaction committed.
                        raise ConnectionResetError("Synthetic lost response")
                    await send(message)

                await app(scope, receive, lose_body)

            listener = cleanup.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            upstream = f"https://127.0.0.1:{listener.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(interrupt_first_submit, ssl_keyfile=str(key),
                                        ssl_certfile=str(cert), log_level="critical", proxy_headers=False))
            worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            cleanup.callback(worker.join, 10)
            cleanup.callback(setattr, server, "should_exit", True)
            wait_for(lambda: server.started)
            self.assertFalse(check_health(upstream, str(cert)))
            self.assertFalse(check_health(upstream, str(cert), origin_secret=secrets.token_urlsafe(32)))
            self.assertTrue(check_health(upstream, str(cert), origin_secret=secret))

            server_log = cleanup.enter_context((root / "gateway.log").open("wb"))
            process = subprocess.Popen(
                ["node", str(ROOT / "tests/interactive_gateway_fixture.mjs"), str(package)],
                env={**os.environ, "KUDILEDGER_UPSTREAM_ORIGIN": upstream,
                     "KUDILEDGER_ORIGIN_SECRET": secret, "NODE_EXTRA_CA_CERTS": str(cert)},
                stdout=server_log, stderr=subprocess.DEVNULL,
            )
            cleanup.callback(shutdown, process)
            port = wait_for(lambda: (root / "gateway.log").read_text().strip())
            client = cleanup.enter_context(httpx.Client(base_url=f"http://127.0.0.1:{port}",
                                                       trust_env=False, timeout=15))
            local_app = create_app(ledger.database_path, require_https=False, account_mail=AccountMail())
            with TestClient(local_app) as local:
                original = local.get("/app")
            separated = client.get("/app")
            self.assertEqual(separated.status_code, 200)
            self.assertEqual(original.content, separated.content)
            self.assertEqual(original.headers["content-security-policy"], separated.headers["content-security-policy"])
            self.assertEqual(separated.headers["cache-control"], "no-store")
            self.assertIn("microphone=()", separated.headers["permissions-policy"])
            self.assertNotIn(secret, separated.text)

            context = ssl.create_default_context(cafile=str(cert))
            with httpx.Client(base_url=upstream, verify=context, trust_env=False) as direct:
                self.assertEqual(direct.get("/app").status_code, 403)
                self.assertEqual(direct.get("/api/v1/auth/businesses").status_code, 403)

            def api(method, path, expected=200, **kwargs):
                response = client.request(method, "/api/v1" + path, **kwargs)
                self.assertEqual(response.status_code, expected, method + " " + path)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("x-kudiledger-origin", response.headers)
                self.assertNotIn(secret, response.text)
                return response.json()

            api("GET", "/auth/businesses", 401)
            auth = api("POST", "/auth/login", json={"email": email, "password": password})
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            self.assertEqual(api("GET", "/auth/businesses")[0]["name"], "KudiLedger Demo Provision Store")
            api("GET", f"/businesses/{other}/customers", 403)
            base = f"/businesses/{business}"
            customer = api("POST", base + "/customers", 201, json={"name": "Musa Demo"})["id"]
            self.assertEqual(api("GET", base + "/customers")["customers"][0]["id"], customer)

            def prepare(payload):
                return api("POST", base + "/recovery", 201, params={"attempt_id": str(uuid4())},
                           json=payload)["id"]

            def apply(payload):
                rid = prepare(payload)
                url = base + "/recovery/" + rid
                result = api("POST", url + "/submit")
                self.assertEqual(result["status"], "saved")
                api("POST", url + "/acknowledge", json={"transaction_id": result["transaction_id"]})
                return result

            sale = {"kind": "sale", "customer_id": customer, "reference": "DEMO-SALE-1",
                    "total": "2500.01", "paid": "1000.00", "confirmed": True}
            api("POST", base + "/recovery", 400, params={"attempt_id": str(uuid4())},
                json={**sale, "confirmed": False})
            path = base + "/recovery/" + prepare(sale)
            api("POST", path + "/submit", 502)
            self.assertTrue(dropped)
            self.assertEqual(submissions, ["/api/v1" + path + "/submit"])
            verified = api("POST", path + "/check")
            self.assertEqual(verified["status"], "committed")
            receipt = api("GET", base + "/receipts", params={"kind": "sale", "transaction_id": verified["transaction_id"]})
            self.assertEqual(receipt["amount"], "2500.01")
            self.assertEqual(receipt["due_at_sale"], "1500.01")
            api("POST", path + "/acknowledge", json={"transaction_id": verified["transaction_id"]})
            api("POST", path + "/submit", 409)
            duplicate = prepare(sale)
            self.assertEqual(api("POST", base + "/recovery/" + duplicate + "/submit")["status"], "committed")
            apply({"kind": "repayment", "customer_id": customer, "reference": "DEMO-REPAY-1",
                   "amount": "500.00", "confirmed": True})
            apply({"kind": "expense", "reference": "DEMO-EXP-1", "category": "Transport",
                   "description": "Shop transport", "amount": "200.00", "confirmed": True})
            today = dt.datetime.now(LAGOS).date().isoformat()
            report = api("GET", base + "/reports/daily", params={"report_date": today})
            for field, expected in {"gross_sales": "2500.01", "paid_at_sale": "1000.00",
                    "repayments_received": "500.00", "recorded_cash_received": "1500.00",
                    "operating_expenses": "200.00", "current_outstanding_debt": "1000.01"}.items():
                self.assertEqual(Decimal(report[field]), Decimal(expected))
            for kind, ref in (("repayment", "DEMO-REPAY-1"), ("expense", "DEMO-EXP-1")):
                self.assertEqual(api("GET", base + "/receipts", params={"kind": kind, "reference": ref})["reference"], ref)
            draft = api("POST", base + "/transaction-drafts",
                        json={"text": "Musa Demo bought provisions worth 5000 naira and paid 2000"})
            self.assertEqual((draft["total_kobo"], draft["paid_kobo"], draft["confirmation_required"]), (500000, 200000, True))
            if browser := find_chromium():
                profile = root / "browser"
                chrome = subprocess.Popen(
                    [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
                     "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                cleanup.callback(shutdown, chrome)
                debug = profile / "DevToolsActivePort"
                debug_port = wait_for(lambda: debug.read_text().splitlines()[0] if debug.stat().st_size else None)
                checked = subprocess.run(
                    ["node", str(ROOT / "tests/interactive_gateway_browser.mjs"),
                     debug_port, f"http://127.0.0.1:{port}/app"],
                    input=json.dumps({"email": email, "password": password}),
                    capture_output=True, text=True, timeout=45,
                )
                self.assertEqual(checked.returncode, 0, checked.stderr)
            elif os.environ.get("KUDILEDGER_REQUIRE_STAGING_BROWSER") == "1":
                self.fail("Chromium is required for the packaged dashboard check")

            invitation = ledger.create_invite("invite@example.test", "Invited Synthetic Shop")
            ledger.confirm_invite_delivery(invitation)
            api("POST", "/auth/invite/complete", json={"token": invitation, "password": password})
            api("POST", "/auth/password-reset", 202, json={"email": email})
            def captured_reset():
                file = next(iter(outbox.glob("*.json")), None)
                try:
                    return json.loads(file.read_text()) if file else None
                except json.JSONDecodeError:
                    return None

            captured = wait_for(captured_reset)
            link = urlsplit(captured["link"])
            self.assertEqual((link.netloc, link.path, link.query), ("dashboard.example.test", "/app", ""))
            purpose, reset_token = link.fragment.split("=", 1)
            self.assertEqual(purpose, "reset")
            replacement = secrets.token_urlsafe(24)
            api("POST", "/auth/password-reset/complete", json={"token": reset_token, "password": replacement})
            api("GET", "/auth/businesses", 401)
            new_auth = api("POST", "/auth/login", json={"email": email, "password": replacement})
            client.headers["Authorization"] = "Bearer " + new_auth["access_token"]
            api("POST", "/auth/logout")
            api("GET", "/auth/businesses", 401)
            with ledger.connect() as db:
                self.assertEqual([tuple(r) for r in db.execute("SELECT total_kobo, paid_kobo FROM sales")],
                                 [(250001, 100000)])
                self.assertEqual([tuple(r) for r in db.execute("SELECT amount_kobo FROM repayments")], [(50000,)])
                self.assertEqual([tuple(r) for r in db.execute("SELECT amount_kobo FROM expenses")], [(20000,)])
