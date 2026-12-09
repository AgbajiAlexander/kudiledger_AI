import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.test_dashboard_recovery import find_chromium
from tests.test_tls_staging import shutdown, wait_for


ROOT = Path(__file__).resolve().parents[1]


class TestDemoLiteBrowser(unittest.TestCase):
    @unittest.skipUnless(find_chromium() and shutil.which("node"), "Chromium and Node are required")
    def test_packaged_demo_with_keyboard_and_synthetic_bookkeeping(self):
        requests = []
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            temporary = Path(directory)
            package = temporary / "site"
            subprocess.run(["node", str(ROOT / "deploy/vercel-demo-lite/package.mjs"), str(package)],
                           timeout=10, check=True)
            config = json.loads((package / "vercel.json").read_text(encoding="utf-8"))

            class StaticSite(SimpleHTTPRequestHandler):
                def handle(self):
                    try:
                        super().handle()
                    except (BrokenPipeError, ConnectionResetError):
                        # Chrome can close an unused speculative socket when it exits.
                        pass

                def end_headers(self):
                    for header in config["headers"][0]["headers"]:
                        self.send_header(header["key"], header["value"])
                    super().end_headers()

                def log_request(self, code="-", size="-"):
                    requests.append((self.command, self.path))

            server = cleanup.enter_context(ThreadingHTTPServer(
                ("127.0.0.1", 0), partial(StaticSite, directory=package / "public")))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cleanup.callback(server.shutdown)
            profile = temporary / "chrome"
            process = subprocess.Popen(
                [find_chromium(), "--headless", "--disable-gpu", "--no-first-run",
                 "--disable-background-networking", "--remote-debugging-address=127.0.0.1",
                 "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ.copy(),
            )
            cleanup.callback(shutdown, process)
            port = wait_for(lambda: (profile / "DevToolsActivePort").read_text().splitlines())[0]
            url = f"http://127.0.0.1:{server.server_port}/"
            subprocess.run(["node", str(ROOT / "tests/demo_lite_browser.mjs"), port, url],
                           timeout=45, check=True)
        self.assertTrue({("GET", "/"), ("GET", "/demo.js"), ("GET", "/demo.css")} <= set(requests))
        self.assertLessEqual(set(requests), {("GET", path) for path in
                                            ("/", "/demo.css", "/demo.js", "/favicon.ico")})
