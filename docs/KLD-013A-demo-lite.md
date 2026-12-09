# KudiLedger Demo Lite

Demo Lite is a personal, non-commercial technical demonstration for fictional bookkeeping. The browser shows a dashboard, Musa Demo’s account, simulated sales, repayments and expenses, chronological activity, and printable sample receipts. It starts with a ₦2,500.01 sale, ₦1,000.00 paid at sale, a ₦500.00 repayment and a ₦200.00 expense. Musa’s outstanding debt is ₦1,000.01.

## Build and preview

From the repository root, choose a new, disposable output directory. Node only packages the files. The deployed site needs no Node runtime.

```text
node deploy/vercel-demo-lite/package.mjs PATH_TO_NEW_OUTPUT
python -m http.server 8043 --bind 127.0.0.1 --directory PATH_TO_NEW_OUTPUT/public
```

Open `http://127.0.0.1:8043/`. The local preview serves static files. The browser test also applies the generated Vercel headers. To verify the build and browser workflow, run:

```text
node --test tests/test_demo_lite.mjs
python -B -m unittest -v tests.test_demo_lite_browser
```

The output allowlist is `vercel.json` plus `public/index.html`, `public/demo.css` and `public/demo.js`. Inspect the output with your file browser before any upload. The package test rejects extra files, verifies the generated restrictions and checks the static asset size. The browser test runs all transaction flows against a loopback-only server with the generated security headers and checks that every observed page request is a static GET.

## Simulation and privacy

Enter a positive naira amount up to ₦9,999,999.99 with up to two decimals. The browser stores and computes amounts in integer kobo. Repayments cannot exceed the displayed debt. A submitted form clears and requires fresh entry before another submission. The demo supports one fictional customer and up to 100 total records per loaded page. It has no ledger audit, data export, synchronization, or bank verification. Sample receipt references are disposable.

Use **Reset demonstration** or refresh to restore the original records. Records live in memory. The demo has no login, storage API, external assets, telemetry, business registration, or remote transaction API. Form values are parsed as amounts and rendered with text nodes. Content Security Policy disables connections and form navigation. Use only fictional values.

## Vercel review preparation

If separately authorized, use only the generated output directory as the project root. Select Other, with no install or build command and `public` as output. Keep Git deployment disabled and omit environment variables, functions and custom domains. Verify the generated headers and package contents on a Preview before sharing. Keep the personal demonstration under the applicable non-commercial hosting terms. Any Vercel project creation, deployment or account change requires further product-owner authorization.

Demo Lite is separate from the full FastAPI, SQLite and gateway application. Any future integration with that application requires a separate milestone and authorization. The demonstration provides no operational approval for the financial platform. Production remains NO-GO.
