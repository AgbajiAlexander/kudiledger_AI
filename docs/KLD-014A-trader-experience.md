# KLD-014A Nigerian trader experience

Demo Lite puts **Money customers owe** and **Money collected** first. The first figure is unpaid customer debt. The second counts amounts paid at sale plus repayments, before expenses. Total sales includes unpaid sales. Business expenses shows money spent. The dashboard links directly to a sale, debt repayment or expense.

The sale form previews the amount still owed on that sale. Enter zero when the customer pays nothing now. The repayment form shows Musa Demo's current debt and previews what remains after the entered payment. Both previews use the same integer-kobo validation as submission. Invalid entries preserve other input, identify the field and explain how to fix it. The repayment confirmation includes the remaining balance. Sample receipts and print output still identify the fictional business, transaction and applicable customer.

## Accessibility and verification

Chrome exercises all seven views at 320, 360, 390, 430, 768 and 1440 px. It also tests 200% root text enlargement at 320 px, Tab and Enter navigation, focus movement, 44 px navigation target height, error handling and receipt print media. Labels, field-linked errors and native output elements provide accessible names and status updates. Focus outlines remain visible, and the UI adds no animation. Manual screen-reader, physical-device and physical-printer tests were outside this milestone.

The browser verifies the seed totals of ₦2,500.01 sales, ₦1,500.00 collected, ₦1,000.01 owed and ₦200.00 expenses. A ₦1.02 sale with ₦0.01 paid previews ₦1.01 owed and produces one record even when submission repeats. A ₦0.02 repayment then leaves ₦1,001.00 owed, and a ₦0.03 expense brings expenses to ₦200.03. Reset and refresh return to the seed. The checks also cover excessive repayments, zero and invalid sale amounts, receipt totals, and empty storage after the workflow.

## Static package

Build with `node deploy/vercel-demo-lite/package.mjs PATH_TO_NEW_OUTPUT` using a new output directory. The hashes below use the canonical Git file bytes with LF line endings. The four-file allowlist, bundle size ceiling and five security headers remain in the package test. The browser uses loopback only and verifies that the demo makes static GET requests.

| File | Bytes | SHA-256 |
|---|---:|---|
| `public/demo.css` | 5516 | `943a0a9ddaace43e87f301a8421a7256b79bf9e9c436c16d138a9e48adbcf22f` |
| `public/demo.js` | 7994 | `99151f748631b17681877287f2cbd8134ab70d52c2c0968f2e9b3eed91316104` |
| `public/index.html` | 6112 | `e0006b19d717132e228d08d2c5ecc01997f97e0869a82a46a49e47437a0cb5a6` |
| `vercel.json` | 852 | `39fd855ee799eb9f19f39c12dc06f50f01c85d5237a25bb98d89cd9774a5ad21` |

Records are fictional and live in memory. The package has no backend, financial write API, registration, remote assets, telemetry or browser persistence. The accepted protected Vercel deployment continues to serve its original package. Merging or uploading this revision requires separate authorization and fresh package and hosted acceptance checks. The full financial platform remains production NO-GO.
