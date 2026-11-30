# KLD-007D slice 3 gated branch writes

This slice exercises an atomic subset of recovery. The caller creates a UUID before sending a confirmed sale, repayment or expense. The immutable financial effect and an exact request/transaction association in the existing journal commit together. There is no separately prepared or partially sent state. After a lost response the client can check that UUID. An exact replay by its still-authorized initiator returns the original ID, and changed payload or scope is rejected. There is no recovery write on check, no second financial POST initiated by the server, and no automatic retry based on absence.

Preparation, submission, acknowledgement, cancellation and clearing on existing owner routes keep their existing state machine. This subset combines submission and journal commit, and omits separate preparation, acknowledgement, cancellation and clearing. Failed writes roll back together with any journal change. A request waiting for the writer slot rechecks its live grants before writing. A revoked actor cannot check or resubmit, even with the same session. Another employee cannot take control. A trusted offline operator may verify the exact stored transaction ID against a snapshot and its scoped financial record. This requires host authorization and exposes no new operator route or transfer policy.

All paths are relative to `/api/v1/organizations/{organization_id}/branches/{branch_id}`.

| Method and path | Capability | Roles |
| --- | --- | --- |
| POST `/customers` | `customer.create` | OWNER, MANAGER, CASHIER |
| POST `/sales` | `sale.record` and `recovery.change_own` | OWNER, MANAGER, CASHIER |
| POST `/repayments` | `repayment.record` and `recovery.change_own` | OWNER, MANAGER, CASHIER |
| POST `/expenses` | `expense.record` and `recovery.change_own` | OWNER, MANAGER, CASHIER |
| GET `/recovery/{attempt_id}` | `recovery.read_own` and stored operation capability | OWNER, MANAGER, CASHIER |

Financial POSTs require a UUID `attempt_id` query parameter. The role, branch and organization come from live authorization. Payload schemas reject extra fields, including client actor and tenant claims. Ledger errors use generic responses and only the saved ID is returned. Customer creation uses the existing customer engine and has no recovery UUID in this slice.

The normal application never imports or mounts the router. Only the in-process synthetic fixture installs it against a disposable database. There is no runtime switch. The existing read router remains unmounted. The financial table and journal schemas are unchanged. This subset tags its journal payloads to keep them separate from legacy list, lookup and acknowledgement retention. The financial transaction ID is stored explicitly, so an equal reference and payload alone cannot prove which attempt posted.

Staff activation remains NO-GO. Before activation, review journal retention, transaction and customer request replay behavior, operator rights after revocation, actual response-loss handling in the UI, mixed-version rollback, scope mappings and operational controls. DigitalOcean remains paused and real trader onboarding remains NO-GO.
