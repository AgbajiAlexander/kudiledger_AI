import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { createGateway } from "../deploy/vercel-interactive/gateway.mjs";
import { packageDashboard } from "../deploy/vercel-interactive/package.mjs";

const id = "10000000-0000-4000-8000-000000000000";
const base = "/api/v1/businesses/" + id;
const secret = "synthetic-origin-test".repeat(2);
const fixtureReply = (value = { status: "saved" }) => ({
  status: 200, headers: { "content-type": "application/json" }, body: Buffer.from(JSON.stringify(value)),
});
function fixture(send, overrides = {}) {
  return createGateway({ origin: "https://origin.example.test", secret, send, ...overrides });
}
function dispatch(gateway, method, target, init = {}) {
  return gateway(new Request("https://frontend.example.test", { ...init, method }), target);
}

test("packages the canonical dashboard with only the allowed files", () => {
  const parent = mkdtempSync(join(tmpdir(), "kld-gateway-build-"));
  try {
    const out = join(parent, "package");
    packageDashboard(out);
    assert.deepEqual(readdirSync(out).sort(), ["api", "gateway.mjs", "package.json", "public", "vercel.json"]);
    assert.deepEqual(readdirSync(join(out, "public")), ["app.html"]);
    assert.deepEqual(readdirSync(join(out, "api")), ["index.mjs"]);
    const html = readFileSync(join(out, "public/app.html"), "utf8");
    assert.equal(html, readFileSync(new URL("../app/web/index.html", import.meta.url), "utf8").replace(/\r\n?/g, "\n"));
    assert(!html.includes(secret));
    const settings = JSON.parse(readFileSync(join(out, "vercel.json"), "utf8"));
    assert.deepEqual(settings.git, { deploymentEnabled: false });
    assert.deepEqual(settings.rewrites, [
      { source: "/app", destination: "/app.html" },
      { source: "/api/v1/:path*", destination: "/api/index" },
    ]);
    assert.throws(() => packageDashboard(out), { code: "EEXIST" });
  } finally { rmSync(parent, { recursive: true, force: true }); }
});

test("admits the dashboard route inventory and forwards canonical queries", async () => {
  const cases = [
    ...["login", "logout", "password-reset", "password-reset/complete", "invite/complete"]
      .map(route => ["POST", "/api/v1/auth/" + route]),
    ["GET", "/api/v1/auth/businesses"],
    ["GET", base + "/customers"], ["POST", base + "/customers"],
    ["GET", base + "/expenses"], ["GET", base + "/reports/daily?report_date=2026-12-03"],
    ["GET", base + "/receipts?kind=sale&reference=one+%26+two"],
    ["GET", base + "/receipts?kind=expense&transaction_id=" + id],
    ["POST", base + "/transaction-drafts"],
    ["GET", base + "/recovery"], ["POST", base + "/recovery?attempt_id=" + id],
    ...["submit", "check", "acknowledge"].map(route => ["POST", base + "/recovery/" + id + "/" + route]),
    ["DELETE", base + "/recovery/" + id + "?action=dismiss"],
  ];
  for (const [method, target] of cases) {
    let calls = 0;
    const gateway = fixture(async (url, options) => {
      calls++;
      assert.equal(url, "https://origin.example.test" + target);
      assert.equal(options.method, method);
      return fixtureReply();
    });
    assert.equal((await dispatch(gateway, method, target)).status, 200, method + " " + target);
    assert.equal(calls, 1);
  }
});

test("rejects unsupported methods, forbidden routes and ambiguous targets before upstream", async () => {
  let calls = 0;
  const gateway = fixture(async () => { calls++; return fixtureReply(); });
  for (const path of [
    "/docs", "/api/index", "/api/v1/auth/organizations", base + "/operator/recovery",
    base + "/sales", base + "/repayments", "/api/v1/auth/staff-invitations/accept",
    base + "/customers/", base + "/./customers", base + "/x/../customers",
    base + "//customers", base + "/%63ustomers", base + "\\customers",
    "/api/v1/businesses/not-a-uuid/customers", "//example.test" + base + "/customers",
  ]) {
    assert.equal((await dispatch(gateway, "GET", path)).status, 404, path);
  }
  assert.equal((await dispatch(gateway, "POST", base + "/expenses")).status, 405);
  assert.equal((await dispatch(gateway, "GET", base + "/receipts?kind=sale&kind=expense")).status, 400);
  assert.equal((await dispatch(gateway, "GET", base + "/receipts?kind=sale&reference=%zz")).status, 400);
  assert.equal((await dispatch(gateway, "GET", base + "/customers?next=https://external.test")).status, 400);
  assert.equal(calls, 0);
});

test("constructs fresh headers and retains only permitted response metadata", async () => {
  const gateway = fixture(async (_url, options) => {
    assert.deepEqual(options.headers, {
      accept: "application/json", authorization: "Bearer mock-bearer",
      "content-type": "application/json", "content-length": 2, "x-kudiledger-origin": secret,
    });
    return { ...fixtureReply({ detail: "Rate limited" }), status: 429, headers: {
      "content-type": "application/json", "retry-after": "60", "set-cookie": "ignored",
      "x-kudiledger-origin": secret, "cache-control": "public", "x-request-id":"a".repeat(32),
    }};
  });
  const reply = await dispatch(gateway, "POST", base + "/customers", {
    headers: {
      authorization: "Bearer mock-bearer", cookie: "session=ignored", "content-type": "application/json",
      "x-forwarded-for": "192.0.2.4", "x-forwarded-proto": "http", "x-kudiledger-origin": "ignored",
    },
    body: "{}",
  });
  assert.equal(reply.status, 429);
  assert.equal(reply.headers.get("retry-after"), "60");
  assert.equal(reply.headers.get("cache-control"), "no-store");
  assert.equal(reply.headers.get("set-cookie"), null);
  assert.equal(reply.headers.get("x-kudiledger-origin"), null);
  assert.deepEqual(await reply.json(), { detail: "Rate limited" });
});

test("rejects oversized requests, untrusted origin configuration and oversized responses", async () => {
  let calls = 0;
  const gateway = fixture(async () => {
    calls++;
    return { ...fixtureReply(), body: Buffer.alloc(2 * 1024 * 1024 + 1) };
  });
  assert.equal((await dispatch(gateway, "POST", base + "/customers", {
    headers: { "content-type": "application/json" }, body: " ".repeat(65537),
  })).status, 413);
  assert.equal((await dispatch(gateway, "POST", base + "/customers", { body: "text" })).status, 415);
  assert.equal(calls, 0);
  assert.equal((await dispatch(gateway, "GET", base + "/customers")).status, 502);
  assert.equal(calls, 1);
  for (const origin of ["http://origin.test", "https://user@origin.test", "https://origin.test/path"]) {
    assert.equal((await dispatch(fixture(() => assert.fail(), { origin }), "GET", base + "/customers")).status, 503);
  }
  assert.equal((await dispatch(fixture(() => assert.fail(), { secret: "" }), "GET", base + "/customers")).status, 503);
});

test("redirects, malformed responses, connection refusal and timeouts fail without retries", async () => {
  const cases = [
    [502, async () => ({ ...fixtureReply(), status: 307 })],
    [502, async () => ({ ...fixtureReply(), body: Buffer.from("<html>") })],
    [502, async () => fixtureReply({ detail: secret })],
    [502, async () => { throw Error("connection refused"); }],
    [504, async ({ signal }) => {
      const keepAlive = setTimeout(() => {}, 1000);
      try { await once(signal, "abort"); throw signal.reason; } finally { clearTimeout(keepAlive); }
    }],
  ];
  for (const [expected, send] of cases) {
    let calls = 0;
    const gateway = fixture((_url, options) => { calls++; return send(options); }, { timeoutMs: 30 });
    const result = await dispatch(gateway, "POST", base + "/recovery/" + id + "/submit");
    assert.equal(result.status, expected);
    assert.equal(calls, 1);
    assert.equal(result.headers.get("cache-control"), "no-store");
    assert(!(await result.text()).includes(secret));
  }
});

test("rejects duplicate keys and hidden or escaped origin credentials", async () => {
  const escapedSecret = "\\u0073" + secret.slice(1);
  for (const payload of [
    '{"diagnostic":"' + secret + '","diagnostic":"redacted"}',
    '{"outer":[{"diagnostic":"' + escapedSecret + '","diagnosti\\u0063":"redacted"}]}',
    '{"outer":[{"a":1,"\\u0061":2}]}',
    '{"message":"' + escapedSecret + '"}',
    '{"' + escapedSecret + '":null}',
  ]) {
    const result = await dispatch(fixture(async () => ({ ...fixtureReply(), body: Buffer.from(payload) })),
      "GET", base + "/customers");
    assert.equal(result.status, 502);
    assert(!(await result.text()).includes(secret));
  }
});

test("validates exact UTF-8 JSON while preserving number lexemes and status", async () => {
  const original = ' { "amount": 2500.0100, "integer": 9007199254740993, "formatted": "0.10",' +
    ' "values": [null, true, false, -0.00e+1, {"a":1}, {"a":2}], "empty": {} } ';
  const endpoint = base + "/customers";
  const valid = await dispatch(fixture(async () => ({ ...fixtureReply(), status: 201, body: Buffer.from(original) })),
    "GET", endpoint);
  assert.equal(valid.status, 201);
  assert.equal(await valid.text(), original);
  for (const body of [
    Buffer.from([0x7b, 0x22, 0xff, 0x22, 0x3a, 0x30, 0x7d]),
    ...['{"a":01}', '{"a":1,}', '{"a":{"b":}}', '[true,]', '{"a":1} trailing',
      '{"a":"\\x20"}', '{"a":1,"B":2, "a":3}', "[".repeat(70) + "]".repeat(70)].map(s => Buffer.from(s)),
  ]) {
    assert.equal((await dispatch(fixture(async () => ({ ...fixtureReply(), body })), "GET", endpoint)).status, 502);
  }
});

test("does not reflect an origin credential that resembles a request ID", async () => {
  const hexSecret = "a".repeat(32);
  const gateway = fixture(async () => ({
    ...fixtureReply(), headers: { "content-type": "application/json", "x-request-id": hexSecret },
  }), { secret: hexSecret });
  const result = await dispatch(gateway, "GET", base + "/customers");
  assert.equal(result.status, 200);
  assert.equal(result.headers.get("x-request-id"), null);
});
