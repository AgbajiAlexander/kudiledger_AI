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
    const csp = config.headers[0].headers.find(header => header.key === "Content-Security-Policy");
    assert.match(csp.value, /connect-src 'none'/);
    assert.match(csp.value, /form-action 'none'/);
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
