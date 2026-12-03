import { request as httpsRequest } from "node:https";

const PREFIX = "/api/v1";
const UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const BUSINESS = PREFIX + "/businesses/" + UUID;
const SECRET = /^[A-Za-z0-9_-]{32,128}$/;
const JSON_TYPE = /^application\/json(?:\s*;\s*charset=utf-8)?$/i;
const AUTHORIZATION = /^Bearer [A-Za-z0-9_-]{1,256}$/i;
const ORIGIN_HEADER = "x-kudiledger-origin";
const REQUEST_LIMIT = 64 * 1024;
const RESPONSE_LIMIT = 2 * 1024 * 1024;
const MAX_JSON_DEPTH = 64;

const routes = [
  [/^\/api\/v1\/auth\/(?:login|logout|password-reset|password-reset\/complete|invite\/complete)$/, ["POST"]],
  [/^\/api\/v1\/auth\/businesses$/, ["GET"]],
  [new RegExp(`^${BUSINESS}/customers$`), ["GET", "POST"]],
  [new RegExp(`^${BUSINESS}/expenses$`), ["GET"]],
  [new RegExp(`^${BUSINESS}/reports/daily$`), ["GET"], "report"],
  [new RegExp(`^${BUSINESS}/receipts$`), ["GET"], "receipt"],
  [new RegExp(`^${BUSINESS}/transaction-drafts$`), ["POST"]],
  [new RegExp(`^${BUSINESS}/recovery$`), ["GET", "POST"], "prepare"],
  [new RegExp(`^${BUSINESS}/recovery/${UUID}/(?:submit|check|acknowledge)$`), ["POST"]],
  [new RegExp(`^${BUSINESS}/recovery/${UUID}$`), ["DELETE"], "clear"],
];

const responseHeaders = {
  "cache-control": "no-store",
  "content-type": "application/json; charset=utf-8",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "referrer-policy": "no-referrer",
  "strict-transport-security": "max-age=31536000",
};

class RequestError extends Error {
  constructor(status, message, headers = {}) {
    super(message);
    this.status = status;
    this.headers = headers;
  }
}

function jsonError(status, detail, headers = {}) {
  return new Response(JSON.stringify({ detail }), { status, headers: { ...responseHeaders, ...headers } });
}

function configuredOrigin(value) {
  if (typeof value !== "string" || !/^https:\/\/[A-Za-z0-9.-]+(?::[0-9]+)?\/?$/.test(value)) return null;
  try { return new URL(value).origin; } catch { return null; }
}

function queryFor(policy, method, raw) {
  if (/%(?![0-9a-f]{2})/i.test(raw) ||
      (raw && !raw.split("&").every(part => /^[a-z_]+=[^&]*$/.test(part)))) {
    throw new RequestError(400, "Invalid query");
  }
  const params = new URLSearchParams(raw);
  const values = Object.fromEntries(params);
  const size = params.size;
  const uuid = new RegExp(`^${UUID}$`);
  let valid = size === 0 && raw === "";
  if (policy === "report") valid = size === 1 && /^\d{4}-\d{2}-\d{2}$/.test(values.report_date ?? "");
  if (policy === "prepare" && method === "POST") {
    valid = size === 1 && uuid.test(values.attempt_id ?? "");
  }
  if (policy === "receipt") {
    const kinds = ["sale", "repayment", "expense"];
    valid = size === 2 && kinds.includes(values.kind) &&
      (uuid.test(values.transaction_id ?? "") || /^[^\x00-\x1f\x7f\ufffd]{1,100}$/u.test(values.reference ?? ""));
  }
  if (policy === "clear") valid = size === 1 && ["cancel", "dismiss"].includes(values.action);
  if (!valid) throw new RequestError(400, "Invalid query");
  return size ? "?" + params.toString() : "";
}

function admit(target, method) {
  if (typeof target !== "string" || target.length > 2048 || /[#\x00-\x20\x7f]/.test(target)) {
    throw new RequestError(400, "Invalid request target");
  }
  const separator = target.indexOf("?");
  const path = separator < 0 ? target : target.slice(0, separator);
  // UUID path parameters need no decoding. Reject ambiguous spellings before constructing a URL.
  if (!/^\/api\/v1(?:\/[a-z0-9-]+)+$/.test(path)) throw new RequestError(404, "Route unavailable");
  const route = routes.find(([pattern]) => pattern.test(path));
  if (!route) throw new RequestError(404, "Route unavailable");
  const [, methods, policy] = route;
  if (!methods.includes(method)) throw new RequestError(405, "Method not allowed", { allow: methods.join(", ") });
  if (separator === target.length - 1) throw new RequestError(400, "Invalid query");
  return path + queryFor(policy, method, separator < 0 ? "" : target.slice(separator + 1));
}

async function requestBody(request, signal) {
  const parts = [];
  let bytes = 0;
  if (!request.body) return undefined;
  if (request.headers.has("content-encoding")) throw new RequestError(415, "Encoded bodies are unsupported");
  const reader = request.body.getReader();
  const abortRead = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", abortRead, { once: true });
  try {
    signal.throwIfAborted();
    while (true) {
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > REQUEST_LIMIT) {
        abortRead();
        throw new RequestError(413, "Request too large");
      }
      parts.push(Buffer.from(value));
    }
    if (bytes === 0) return undefined;
    if (request.method !== "POST") throw new RequestError(400, "Unexpected request body");
    if (!JSON_TYPE.test(request.headers.get("content-type") ?? "")) {
      throw new RequestError(415, "JSON is required");
    }
    return Buffer.concat(parts);
  } finally {
    signal.removeEventListener("abort", abortRead);
    reader.releaseLock();
  }
}

// Use a fresh HTTPS request with no redirect, connection reuse or retry behavior.
export function sendOnce(url, { method, headers, body, signal }) {
  return new Promise((resolve, reject) => {
    const upstream = httpsRequest(url, { method, headers, signal, agent: false }, response => {
      const parts = [];
      let bytes = 0;
      response.on("error", reject);
      response.on("data", chunk => {
        bytes += chunk.length;
        if (bytes > RESPONSE_LIMIT) {
          response.destroy(new Error("Upstream response too large"));
          return;
        }
        parts.push(chunk);
      });
      response.on("end", () => resolve({
        status: response.statusCode,
        headers: response.headers,
        body: Buffer.concat(parts),
      }));
    });
    upstream.on("error", reject);
    upstream.end(body);
  });
}

function validatedPayload(body, secret) {
  const payload = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(body);
  if (payload.includes(secret)) throw new Error("Invalid backend JSON");
  const token = /[ \t\r\n]*(?:"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null|[{}\[\],:])/y;
  let current;

  function advance() {
    const match = token.exec(payload);
    if (!match) throw new Error("Invalid backend JSON");
    current = match[0].trimStart();
  }

  function stringValue() {
    if (!current.startsWith('"')) throw new Error("Invalid backend JSON");
    const decoded = JSON.parse(current);
    if (decoded.includes(secret)) throw new Error("Invalid backend JSON");
    return decoded;
  }

  function value(depth) {
    if (depth > MAX_JSON_DEPTH) throw new Error("Invalid backend JSON");
    if (current !== "{" && current !== "[") {
      if (current.startsWith('"')) stringValue();
      else if (!/^[-0-9tfn]/.test(current)) throw new Error("Invalid backend JSON");
      return;
    }
    const object = current === "{";
    const close = object ? "}" : "]";
    const keys = object ? new Set() : null;
    advance();
    if (current === close) return;
    while (true) {
      if (object) {
        const key = stringValue();
        if (keys.has(key)) throw new Error("Invalid backend JSON");
        keys.add(key);
        advance();
        if (current !== ":") throw new Error("Invalid backend JSON");
        advance();
      }
      value(depth + 1);
      advance();
      if (current === close) return;
      if (current !== ",") throw new Error("Invalid backend JSON");
      advance();
    }
  }

  advance();
  if (current !== "{" && current !== "[") throw new Error("Invalid backend JSON");
  value(0);
  if (!/^[ \t\r\n]*$/.test(payload.slice(token.lastIndex))) throw new Error("Invalid backend JSON");
  // Validate lexical numbers without converting them to JavaScript Number.
  return payload;
}

export function createGateway({ origin, secret, timeoutMs = 10000, send = sendOnce }) {
  const upstream = configuredOrigin(origin);
  return async (request, target) => {
    const timer = AbortSignal.timeout(timeoutMs);
    try {
      const path = admit(target, request.method);
      if (!upstream || typeof secret !== "string" || !SECRET.test(secret)) {
        return jsonError(503, "Service unavailable");
      }
      const authorization = request.headers.get("authorization");
      if (authorization !== null && !AUTHORIZATION.test(authorization)) {
        throw new RequestError(400, "Invalid authorization header");
      }
      const body = await requestBody(request, timer);
      const headers = { accept: "application/json", [ORIGIN_HEADER]: secret };
      if (authorization) headers.authorization = authorization;
      if (body) {
        headers["content-type"] = "application/json";
        headers["content-length"] = body.length;
      }
      const reply = await send(upstream + path, { method: request.method, headers, body, signal: timer });
      if (!Number.isInteger(reply.status) || (reply.status >= 300 && reply.status < 400) ||
          reply.status < 200 || reply.status > 599 || reply.headers["content-encoding"] ||
          !JSON_TYPE.test(reply.headers["content-type"] ?? "") || reply.body.length > RESPONSE_LIMIT) {
        return jsonError(502, "Invalid backend response");
      }
      const payload = validatedPayload(reply.body, secret);
      const outgoing = { ...responseHeaders };
      if (/^\d{1,8}$/.test(reply.headers["retry-after"] ?? "")) {
        outgoing["retry-after"] = reply.headers["retry-after"];
      }
      if (/^[a-f0-9]{32}$/.test(reply.headers["x-request-id"] ?? "") &&
          reply.headers["x-request-id"] !== secret) {
        outgoing["x-request-id"] = reply.headers["x-request-id"];
      }
      return new Response(payload, { status: reply.status, headers: outgoing });
    } catch (error) {
      if (error instanceof RequestError) return jsonError(error.status, error.message, error.headers);
      if (timer.aborted) return jsonError(504, "Backend response not confirmed");
      return jsonError(502, "Backend response not confirmed");
    }
  };
}
