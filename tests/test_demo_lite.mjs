import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { inspectDemo, packageDemo } from "../deploy/vercel-demo-lite/package.mjs";

test("Demo Lite packages only public static assets and disables remote activity", () => {
  const root = mkdtempSync(join(tmpdir(), "kld-demo-package-"));
  const output = join(root, "site");
  try {
    packageDemo(output);
    inspectDemo(output);
    assert.throws(() => packageDemo(output), /EEXIST/);
    const config = JSON.parse(readFileSync(join(output, "vercel.json")));
    assert.equal(config.outputDirectory, "public");
    assert.equal(config.git.deploymentEnabled, false);
    assert.equal(config.installCommand, "");
    assert.equal(config.buildCommand, "");
    assert(!config.functions && !config.rewrites);
    assert.deepEqual(config.headers, [{ source: "/(.*)", headers: [
      { key: "Content-Security-Policy", value: "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'" },
      { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
      { key: "Referrer-Policy", value: "no-referrer" },
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "X-Robots-Tag", value: "noindex, nofollow" },
    ] }]);
    const paths = ["index.html", "demo.css", "demo.js"].map(file => join(output, "public", file));
    assert(paths.reduce((size, path) => size + statSync(path).size, 0) < 24_000);
    const html = readFileSync(paths[0], "utf8");
    const js = readFileSync(paths[2], "utf8");
    assert(html.includes("DEMO MODE — Fictional data. No real financial transactions are recorded."));
    assert.doesNotMatch(html, /https?:|type="password"|autocomplete="(?:email|tel)"|log in|register account/i);
    assert.doesNotMatch(js, /\b(?:fetch|XMLHttpRequest|WebSocket|sendBeacon|localStorage|sessionStorage|indexedDB|cookie|innerHTML)\b|\/api\//);
    writeFileSync(join(output, "public", "unapproved.sqlite"), "synthetic sentinel");
    assert.throws(() => inspectDemo(output), /unexpected paths/);
  } finally {
    rmSync(root, { recursive: true });
  }
});
