# KLD-007D slice 1 financial authorization design

Baseline `180cd89c2c0c226f42a791f6ea46dd245b568544` passed its [required release gate](https://github.com/AgbajiAlexander/kudiledger_AI/actions/runs/46149935155/job/140994552105). Staff financial activation remains **NO-GO**.

## Route-to-permission inventory

Paths are relative to `/api/v1/businesses/{business_id}`. Every listed route currently uses the **legacy owner policy**. For mapped businesses it requires both owner grants and the mapped default branch. For unmapped legacy businesses it permits a verified legacy owner only under compatibility. Operator routes additionally require a separate legacy operator grant. That live behavior applies to every row below. The fine-grained capabilities and role column describe **proposed** staff behavior. No listed endpoint calls the new resolver.

For any later branch-scoped equivalent, all rows require the organization and branch to match the authenticated membership or assignment. Use the verified ledger branch ID for every object predicate. **R** means authorization plus records in one explicit read snapshot. **W** means authorization after acquiring the immediate writer transaction, with financial effects and journal mutations scoped to it. **Actor** adds the attempt's initiating user constraint. **Grant** requires separate audited operator authorization. **O** owner, **M** manager, **C** cashier, **A** accountant. Proposed operator capabilities below are outside the financial resolver.

| Method and path | Existing service | Proposed capability | Proposed roles | Effect | Scope boundary |
| --- | --- | --- | --- | --- | --- |
| `POST /transaction-drafts` | `draft_business_transaction` | Pending separate policy | O | read-only draft | R |
| `POST /customers` | `add_customer` | `customer.create` | O M C | write | W |
| `GET /customers` | `list_business_customers` | `customer.read` | O M C A | read | R |
| `GET /customers/{customer_id}/balance` | `get_balance` | `customer.read` | O M C A | read | R |
| `POST /sales` | `add_sale` | `sale.record` | O M C | write | W |
| `POST /repayments` | `add_repayment` | `repayment.record` | O M C | write | W |
| `GET /customers/{customer_id}/repayments` | `get_repayments` | `repayment.read` | O M C A | read | R |
| `POST /expenses` | `record_expense` | `expense.record` | O M C | write | W |
| `GET /expenses` | `list_expenses` | `expense.read` | O M A | read | R |
| `GET /expenses/summary` | `expense_summary` | `expense.read` | O M A | read | R |
| `POST /adjustments` | `adjust_customer_balance` | `adjustment.record` | O | write | W |
| `GET /customers/{customer_id}/adjustments` | `get_adjustments` | `adjustment.read` | O M A | read | R |
| `POST /sale-reversals` | `reverse_unpaid_sale` | `reversal.record` | O | write | W |
| `GET /sale-reversals` | `list_sale_reversals` | `reversal.read` | O M A | read | R |
| `GET /customers/{customer_id}/statement` | `customer_statement` | `statement.read` | O M A | read | R |
| `GET /reports/daily` | `daily_summary` | `report.daily` | O M A | read | R |
| `GET /transactions/lookup` | `lookup_transaction` | `transaction.lookup` | O M A | read | R |
| `GET /receipts` | `transaction_receipt` | `receipt.read` | O M A | read | R |
| `GET /recovery` | `list_recovery` | `recovery.read_own` | O M C | read | R, actor |
| `POST /recovery` | `prepare_recovery` | `recovery.change_own + kind write` | O M C | journal write | W, actor |
| `POST /recovery/{attempt_id}/submit` | `submit_recovery` | `recovery.change_own + kind write` | O M C | financial write | W, actor |
| `POST /recovery/{attempt_id}/check` | `check_recovery` | `recovery.change_own + kind write` | O M C | journal write | W, actor |
| `POST /recovery/{attempt_id}/acknowledge` | `acknowledge_recovery` | `recovery.change_own + kind write` | O M C | journal write | W, actor |
| `DELETE /recovery/{attempt_id}` | `clear_recovery` | `recovery.change_own + kind write` | O M C | journal write | W, actor |
| `GET /operator/recovery` | `list_operator_recovery` | `recovery.admin.read` | Separate grant only | read | R, grant |
| `POST /operator/recovery/{attempt_id}/decisions` | `decide_recovery` | `recovery.admin.decide` | Separate grant only | journal write | W, grant |
| `GET /operator/recovery/{attempt_id}/audit` | `operator_recovery_audit` | `recovery.admin.read` | Separate grant only | read | R, grant |

There is no financial export endpoint. `export.branch` is a reserved policy decision for O and A within the verified branch. It has no handler. Consolidated reporting, staff management and operator decisions require separate policies outside this resolver. The existing host operator-grant command is outside the HTTP matrix and grants no new staff roles. Scope the future operator grant to case, branch, actor, expiry and action.

## Least privilege and integrity

- Authorization uses a live server-side session, verified organization/branch pair and stored role. Owners need both effective-owner grants. Staff need the exact branch assignment. Unknown capabilities and invalid grants fail closed. Unmapped branches have no access through this resolver, even when compatibility authorizes legacy owner endpoints.
- The resolver requires an already-open transaction. A writer must enter it with `BEGIN IMMEDIATE` and hold it through the write. A read must keep authorization and branch-scoped object access in the same snapshot. A pre-revocation snapshot may return its old data; newly started checks after revocation deny access.
- The resolver returns a verified scope, not authority over arbitrary object IDs. Filter customers, transactions and receipts by the scope's branch ID plus object ID or reference. Filter personal recovery by verified branch, actor and attempt ID. A recovery submit must separately check the stored operation kind's write capability, existing payload and confirmation. A read capability cannot authorize corrections or reversals.
- Cashiers can use scoped operational customer and repayment reads and ordinary recording. Managers have broader branch reporting reads. Accountants have scoped read/report/export policy and no writes. Corrections and reversals are owner-only. Owner access never implies recovery-operator, platform administration or consolidated-report permission. Existing ledger calculation, confirmation, immutable records, reference uniqueness and receipt format remain in the legacy service paths.

## Proposed implementation slices

1. **Policy and security tests (this PR).** Inventory legacy routes, factor the mapped role query, and add an internal scoped resolver. Verify synthetic scope, stale sessions after revocation and legacy denial. No schema change and no staff API.
2. **Branch-scoped read adapters under a closed gate.** Reuse snapshot-aware object queries. Define field-level redaction, black-box test wrong-object IDs and references, and keep production routing closed. Maintain owner API compatibility across old databases.
3. **Branch-scoped confirmed writes and recovery under a closed gate.** Require operation-specific permissions in the writer transaction. Keep duplicate-reference, exact-kobo, immutable write and atomic recovery behavior. Test concurrent revocation, lost responses, cross-branch substitution and backward-compatible receipts. Keep corrections and operator actions separate.
4. **Activation review and rollback rehearsal.** Verify mapping completeness and approved catch-up for v2/v3, retire incompatible writers, close API and device test gates, and obtain explicit product-owner approval before enabling any staff route. Retain compatibility and rollback evidence until a separate approved transition.

Each slice requires the full release gate plus synthetic cross-organization, cross-branch, revocation, financial, receipt, Lagos reporting, recovery and account lifecycle regressions. No paid deployment and no real trader onboarding.

## Open product and security decisions

Approve cashier visibility for transaction lookup, receipt reprints (including expense receipts), historical repayment fields and customer details before exposing any of them to staff. Approve whether managers can export, whether correction and reversal histories need redaction, and export format, retention and audit. Define behavior for revoked staff with unresolved attempts, including reassignment to separately approved support. Confirm whether any narrowly scoped accountant role can use consolidated reporting in a later milestone. The conservative policy in this slice leaves broad cashier lookup and receipt access unavailable. There is no staff UI, production policy toggle or activation.
