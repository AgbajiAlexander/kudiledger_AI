# KLD-007D slice 2 gated branch financial reads

The production ASGI factory never mounts the branch-read router. There is no environment setting, policy-mode switch, API parameter, header or public toggle that mounts it. The explicit synthetic gate lives in `TestBranchReads.client(enable_synthetic_reads=True)`. That fixture creates an isolated temporary synthetic database and mounts the router on its in-process test app. The router module has no standalone ASGI application. Enabling real routing would require a reviewed change to application composition. Schema migration, invitations, assignments and mapped-only policy selection leave these URLs absent. Tests verify 404 on all seven URLs in the standard app, including with an owner session, staff assignment, explicit header, environment variables and mapped-only policy. The test router is excluded from OpenAPI.

All paths below are GET under `/api/v1/organizations/{organization_id}/branches/{branch_id}`. Owners require effective ownership. Other principals must have a current assignment to the exact branch. O is owner, M is manager, C is cashier, and A is accountant.

| Path | Capability | Roles | Fields and scope |
| --- | --- | --- | --- |
| `/customers` | `customer.read` | O M C A | Branch customer IDs, display names and exact outstanding balances. No contact or identity fields. |
| `/customers/{customer_id}/balance` | `customer.read` | O M C A | Outstanding balance and currency only. |
| `/customers/{customer_id}/repayments` | `repayment.read` | O M C A | Scoped customer history. Cashiers receive amount and recorded time only. No independent reference lookup. |
| `/expenses` | `expense.read` | O M A | Structured amount, category, time and scoped record identifiers. Free-text descriptions are suppressed. |
| `/expenses/summary` | `expense.read` | O M A | Branch count and total. |
| `/customers/{customer_id}/statement` | `statement.read` | O M A | Scoped transaction amounts and references, including adjustments and reversals. |
| `/reports/daily` | `report.daily` | O M A | Branch totals using the existing Lagos period and exact-kobo logic. |

SQLite establishes authorization and data access in one read snapshot. Each query uses the resolver's branch ID. Authorization runs before scoped object lookup. Missing and foreign objects share a generic 404, access denials are generic 403, and the existing middleware emits route templates without object identifiers or bearer values. Authorized responses use no-store. More restrictive response projections are specific to the gated adapters. Legacy owner routes and their payloads stay compatible.

A read begun before revocation may complete with its old authorized snapshot. New reads after commit are denied, including when using an existing session. Tests cover duplicate names across branches, wrong-branch objects, role and schema failures, revocation races, and deny-by-default coverage for every registered adapter. Existing authorization tests continue to deny staff on all legacy financial routes.

Receipt reprints, unrestricted transaction lookup, exports, recovery, and writes are outside this slice. Before activation, approve staff field projections (especially cashier names and history and statement references), validate deployment controls, complete mapping reconciliation and rollback rehearsal, and obtain a separate product-owner decision. There is no migration. DigitalOcean remains paused and real trader onboarding remains NO-GO.
