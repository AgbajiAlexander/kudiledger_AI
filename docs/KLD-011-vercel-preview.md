# KLD-011 Vercel deployment decision

The first proposed Vercel release is a protected, read-only preview of fixed fictional bookkeeping records. The local FastAPI application remains the interactive MVP. The preview is separate from the application and needs no credentials, database, Python runtime or environment variables.

| Option | Decision |
| --- | --- |
| Vercel frontend and persistent FastAPI backend | Preferred for a future writable staging release. Keep one approved backend writer on local durable storage, with consistent off-host backups. Use the existing HTTPS and trusted-proxy deployment design. Design a same-origin frontend and API path before connecting them. Reverify bearer-session behavior, tenant scoping, CSP, no-store responses and proxy headers end to end. A backend outage must block writes and preserve uncertain recovery attempts. |
| Vercel Functions with a durable database | Separate migration project. Rework SQLite DDL, SQL dialect, transaction locking, idempotency constraints and recovery-journal operations together. Migrate identities, revocations, audit and backup/restore semantics behind a tested rollout. Reconcile historical IDs and integer kobo and inject process exits and concurrent writes. |
| Read-only Vercel preview | Implemented as the proposed first online step. Static HTML/CSS, hardcoded fictional data and no write path. |

Vercel supports FastAPI and Python 3.13. FastAPI is packaged as a Function and its local filesystem is read-only except ephemeral scratch space. The current ledger opens SQLite connections against a local path. Ledger writes, recovery transitions, identity and session revocation, receipts and audit queries need a shared durable database. Local mail capture writes private files. Existing backup/restore and monitoring use a persistent staging host and scheduled jobs. Neither a healthy Function endpoint nor a temporary database proves ledger durability. [FastAPI](https://vercel.com/docs/frameworks/backend/fastapi) / [Python runtime](https://vercel.com/docs/functions/runtimes/python) / [Function filesystem](https://vercel.com/docs/functions/runtimes#file-system-support)

## Preview artifact

The only project root is `deploy/vercel-preview`. Its `public` output contains `index.html` and `preview.css` only. The config skips install/build commands and disables Git-triggered deployments. CSP denies scripts, connections, forms and framing. Keep the deployment source limited to this directory in a new staging folder. Never upload the repository root or copy a database, mail capture, credential file, app source or environment file into that folder. See the [Vercel configuration reference](https://vercel.com/docs/project-configuration/vercel-json) and [Git deployment settings](https://vercel.com/docs/project-configuration/git-configuration).

For local layout inspection, open `deploy/vercel-preview/public/index.html` in a browser. A local file illustrates the rendered page. It cannot verify Vercel headers, protection or routing.

## Required before publishing

1. Confirm the owner's authorized Vercel team and existing project, eligible plan, review roster and spend limits. Hobby is restricted to personal noncommercial use. The listed Pro base price is USD 20/month, excluding taxes and potential usage or access-control costs. Confirm actual account terms and charges before any change. [Plan terms](https://vercel.com/legal/terms) / [Pricing](https://vercel.com/pricing)
2. On the existing authorized project verify active Vercel Authentication and Standard Protection for Preview, the approved reviewers, and no unintended bypass exceptions. Verify the preview has no production domain or public alias. Disable automatic deploys and stage only the reviewed static files. Do not create or promote a production deployment. [Deployment Protection](https://vercel.com/docs/deployment-protection)
3. Publish a Preview only after the preceding controls are confirmed. Before sharing its URL verify that a clean unauthenticated session cannot retrieve either the HTML or the CSS, and that an authorized reviewer can. Check CSP, cache headers, HTTPS, absence of app/API/build outputs, and rejection of financial write requests. If protection differs from the approved settings, stop and contain the preview before sharing.
4. Set a review end date and remove the preview through the approved Vercel account after review. Preserve evidence without access links or secrets.

## Writable staging gates

Complete the persistent backend approval and separately test startup, pinned dependencies, cross-tenant denial, receipts, duplicate/recovery behavior after process restart, concurrency, TLS, proxy trust, backup restore and monitoring alerts against synthetic data. Keep operator scope and audit retention intact. The local voice capture demo uses a synthetic sample transcript. Real recognition, financial automation, WhatsApp and payment integration remain outside this release.

Group B = FAIL. Stage B = NOT_VERIFIED. Group C = NOT AUTHORIZED. Operational signoffs = PENDING. Production = NO-GO.
