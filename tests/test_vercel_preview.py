"""Check the published Vercel tree without starting a server or calling Vercel."""

import json
import unittest
from html.parser import HTMLParser
from pathlib import Path


PREVIEW = Path(__file__).resolve().parents[1] / "deploy" / "vercel-preview"


class PreviewMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.resources = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.resources.extend((key, value) for key, value in attrs if key in {"href", "src", "action"})


class TestVercelPreview(unittest.TestCase):
    def test_only_static_synthetic_files_can_be_published(self):
        files = {p.relative_to(PREVIEW).as_posix() for p in PREVIEW.rglob("*") if p.is_file() or p.is_symlink()}
        self.assertEqual(files, {"vercel.json", "public/index.html", "public/preview.css"})
        self.assertFalse(any(p.is_symlink() for p in PREVIEW.rglob("*")))
        config = json.loads((PREVIEW / "vercel.json").read_text(encoding="ascii"))
        self.assertEqual(config.pop("framework"), None)
        self.assertEqual(config.pop("installCommand"), "")
        self.assertEqual(config.pop("buildCommand"), "")
        self.assertEqual(config.pop("outputDirectory"), "public")
        self.assertEqual(config.pop("git"), {"deploymentEnabled": False})
        self.assertEqual(set(config), {"headers"})
        rule, = config["headers"]
        self.assertEqual(rule["source"], "/(.*)")
        headers = {header["key"]: header["value"] for header in rule["headers"]}
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(headers["Content-Security-Policy"],
                         "default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    def test_preview_makes_no_requests_to_an_app_or_provider(self):
        page = (PREVIEW / "public" / "index.html").read_text(encoding="ascii")
        parser = PreviewMarkup()
        parser.feed(page)
        self.assertFalse({"form", "script", "iframe", "object", "embed", "input"} & set(parser.tags))
        self.assertEqual(parser.resources, [("href", "preview.css")])
        self.assertIn("Read-only demonstration", page)
        self.assertIn("Fictional records", page)
        for text in ("DEMO-SALE-1", "DEMO-REPAY-1", "DEMO-EXP-1", "2,500.01", "1,500.00", "200.00", "1,000.01"):
            self.assertIn(text, page)
