# KLD-012B interactive dashboard and gateway

The interactive package serves the existing trader dashboard and forwards a limited same-origin API to the persistent FastAPI host. It is separate from the [KLD-011 read-only preview](KLD-011-vercel-preview.md). The backend retains SQLite, business authorization, exact kobo, confirmations, references, recovery, receipts and audit behavior.

## Package locally

Run from the repository root with Node 24 and an unused destination directory outside the checkout:

```text
node deploy/vercel-interactive/package.mjs PATH_TO_NEW_PROJECT_DIRECTORY
node --test tests/test_interactive_gateway.mjs
python -B -m unittest -v tests.test_interactive_gateway
```

The Python integration test uses the existing dependencies, OpenSSL, Node and Chrome, and provisions a disposable TLS FastAPI origin, temporary SQLite and a local emulator for the packaged Node entry point. Set `KUDILEDGER_REQUIRE_STAGING_BROWSER=1` to require Chrome. It makes no requests to Vercel or mail providers. The browser fixture talks to loopback HTTP and the gateway verifies TLS to the origin against an isolated test certificate.

For a separately approved Vercel setup, the project root is the generated directory. Stage only that directory, never the repository root. The project uses the Other framework preset, no dependency install or build, Node 24 and the generated `public` output. Auto-deploys are disabled. `/app` serves the generated dashboard, and `/api/v1/*` rewrites to the shared Node Web handler. The handler authorizes the original request target it receives. Verify the deployed adapter preserves that target and rejects unsupported or ambiguous paths, including normalized paths, at the edge. Local tests cannot establish provider routing behavior. [Vercel Node runtime](https://vercel.com/docs/functions/runtimes/node-js) / [Project configuration](https://vercel.com/docs/project-configuration/vercel-json)

The packager reads the canonical `app/web/index.html`. It normalizes line endings the same way as FastAPI and hashes the exact delivered script/style blocks for CSP. It packages only the HTML, configuration and gateway entry files, with no environment or database files. The one-time invitation or reset fragment still opens the same `/app` form and is removed in the browser before the form submits its token in a JSON body. The browser bearer token stays in memory. The recovery marker storage is unchanged. Hosted browser permissions disable microphone, camera and geolocation.

## Origin and transport

| Setting | Location and value |
| --- | --- |
| `KUDILEDGER_UPSTREAM_ORIGIN` | Gateway runtime only. Fixed HTTPS origin with optional port. No path, query, user information or fragment. |
| `KUDILEDGER_ORIGIN_SECRET` | Gateway runtime and FastAPI service only. Same high-entropy base64url secret on both sides, 32 to 128 characters, provisioned outside Git. |
| `KUDILEDGER_ORIGIN_MODE` | Set `gateway` explicitly for this topology. Omitted mode defaults to `local` only for HTTP development. The original Caddy-served staging configuration explicitly selects `direct`. |
| `KUDILEDGER_REQUIRE_HTTPS` | Set FastAPI to `1` explicitly for the hosted gateway origin. HTTPS startup rejects a missing mode, and the hosted entry rejects every mode except `gateway`. |
| `KUDILEDGER_PUBLIC_ORIGIN` | FastAPI mail configuration. Set to the approved dashboard origin for links. Keep capture-only mail for synthetic staging. |

Use `app.api.hosted:app` as the Uvicorn target for the gateway-only backend. This entry refuses to start if either required setting is missing, local/direct mode is selected, HTTPS is disabled, or the credential fails validation. Use `app.api.main:app` for loopback development and the existing direct Caddy staging service. For existing direct HTTPS configuration, add the explicit mode in the next approved config update before restarting against this revision.

The gateway forwards only a well-formed bearer header and JSON request body, plus its own origin credential. It constructs a fresh outbound header set. Client cookies, host overrides, forwarded headers and fake origin credentials are discarded. It makes one TLS request with no redirect or financial retry, limits bodies to 64 KiB in and 2 MiB out, and applies a 10-second gateway timeout. It validates UTF-8 and JSON, rejects duplicate object keys and raw or JSON-escaped credentials, and returns the validated payload without converting financial numbers. It forwards relevant status codes, a bounded retry delay and a safe request ID, and suppresses upstream cookies, redirects and arbitrary headers. Errors use fixed messages and no-store. The gateway adds no request-body or credential logging.

FastAPI compares the origin credential in constant time for a single ASCII header. Gateway admission leaves normal user, business and transaction authorization in force. An application-layer credential complements, and does not replace, network and TLS controls. Keep Uvicorn on loopback behind approved Caddy, restrict origin access to the approved transport where possible, and trust only the actual reverse proxy. The gateway deliberately forwards no client IP; origin IP-based limits currently see the proxy peer. Validate rate limiting at the authenticated edge and under shared-carrier traffic before any real pilot. Verify trusted forwarding, certificate renewal, credential rotation, Preview protection, absence of public bypass and application reset links on the approved host.

## Forwarded routes

All paths below start with `/api/v1`. Business and recovery identifiers use the canonical UUID form. Unknown query keys, repeated parameters and ambiguous path spellings are rejected as seen by the handler.

| Methods | Routes |
| --- | --- |
| POST | `/auth/login`, `/auth/logout`, `/auth/password-reset`, `/auth/password-reset/complete`, `/auth/invite/complete` |
| GET | `/auth/businesses` |
| GET, POST | `/businesses/{business}/customers` |
| GET | `/businesses/{business}/expenses`, `/reports/daily?report_date=...`, `/receipts?kind=...&reference=...` or `transaction_id=...` (all business-scoped) |
| POST | `/businesses/{business}/transaction-drafts` |
| GET, POST | `/businesses/{business}/recovery`; POST requires the dashboard's `attempt_id` query |
| POST | `/businesses/{business}/recovery/{attempt}/submit`, `/check`, `/acknowledge` |
| DELETE | `/businesses/{business}/recovery/{attempt}?action=cancel` or `dismiss` |

The dashboard records sales, repayments and expenses via prepare/submit/check/acknowledge on the recovery journal. Direct financial-write routes and operator, administration, OpenAPI, backup and mail-capture routes are outside the gateway. A 502 or 504 after submitting a write remains an unknown outcome. Check the original recovery attempt and reference before entering another transaction. A matching committed receipt can be reopened without a second write.

## KLD-012C hosted acceptance gates

Before approving staging, verify actual Vercel request-target preservation, including encoded and normalized paths, query and duplicate-header behavior. Verify direct-origin denial, TLS and proxy trust, shared-carrier rate limiting, response cache restrictions and provider log redaction. The local emulator does not establish these controls. Approve a commercial-eligible project, persistent backend, access protection, availability checks, backups and operator roles separately.

No Vercel deployment or host changes are part of this milestone. Stage B remains NOT_VERIFIED and production remains NO-GO.
