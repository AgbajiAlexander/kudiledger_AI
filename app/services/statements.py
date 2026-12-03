from app.conversation.transaction_drafts import draft
from app.db.ledger import from_kobo
from app.services.reversals import ReversalLedger


class StatementLedger(ReversalLedger):
    """Produce a customer debt statement from immutable records."""

    def customer_statement(self, token, business_id, customer_id):
        with self._authorized_read(token, business_id) as db:
            return self._customer_statement(db, business_id, customer_id)

    def _customer_statement(self, db, business_id, customer_id):
        # Check customer ownership through the existing ledger.
        authoritative_balance = self._balance_kobo(
            db, business_id, customer_id
        )

        rows = db.execute(
            """
            SELECT id, reference, kind, delta_kobo,
                   created_at, source_order, sequence
            FROM (
                SELECT id, sale_reference AS reference,
                       'SALE' AS kind,
                       total_kobo - paid_kobo AS delta_kobo,
                       created_at,
                       1 AS source_order,
                       rowid AS sequence
                FROM sales
                WHERE business_id = ? AND customer_id = ?

                UNION ALL

                SELECT id, repayment_reference,
                       'REPAYMENT', -amount_kobo,
                       created_at, 2, rowid
                FROM repayments
                WHERE business_id = ? AND customer_id = ?

                UNION ALL

                SELECT id, adjustment_reference,
                       'ADJUSTMENT', delta_kobo,
                       created_at, 3, rowid
                FROM debt_adjustments
                WHERE business_id = ? AND customer_id = ?

                UNION ALL

                SELECT r.id, r.reversal_reference,
                       'SALE_REVERSAL', -r.amount_kobo,
                       r.created_at, 4, r.rowid
                FROM sale_reversals r
                JOIN sales s ON s.id = r.sale_id
                WHERE r.business_id = ?
                  AND s.business_id = ?
                  AND s.customer_id = ?
            )
            ORDER BY created_at, source_order, sequence
            """,
            (
                business_id, customer_id,
                business_id, customer_id,
                business_id, customer_id,
                business_id, business_id, customer_id,
            ),
        ).fetchall()

        running_balance = 0
        transactions = []

        for row in rows:
            running_balance += row["delta_kobo"]

            transactions.append({
                "id": row["id"],
                "reference": row["reference"],
                "type": row["kind"],
                "date": row["created_at"],
                "debt_change": str(
                    from_kobo(row["delta_kobo"])
                ),
                "running_balance": str(
                    from_kobo(running_balance)
                ),
            })

        return {
            "business_id": business_id,
            "customer_id": customer_id,
            "currency": "NGN",
            "transactions": transactions,
            "transaction_count": len(transactions),
            "closing_balance": str(
                from_kobo(authoritative_balance)
            ),
            "reconciled": (
                running_balance == authoritative_balance
            ),
        }

    def draft_business_transaction(self, token, business_id, text):
        with self._authorized_read(token, business_id) as db:
            def find_customers(name):
                folded = name.casefold()
                matches = []
                rows = db.execute("SELECT id, name FROM customers WHERE business_id = ?", (business_id,))
                for row in rows:
                    if row["name"].casefold() == folded:
                        matches.append(row["id"])
                        if len(matches) == 2:
                            break
                return matches

            return draft(text, find_customers)

    def list_business_customers(self, token, business_id):
        """Return customers with their current debt balances."""
        with self._authorized_read(token, business_id) as db:
            return self._list_business_customers(db, business_id)

    def _list_business_customers(self, db, business_id):
        rows = db.execute(
            """SELECT id, name
               FROM customers
               WHERE business_id = ?
               ORDER BY name COLLATE NOCASE, id""",
            (business_id,),
        ).fetchall()

        customers = []
        total_kobo = 0

        for row in rows:
            balance = self._balance_kobo(
                db, business_id, row["id"]
            )
            total_kobo += balance

            customers.append({
                "id": row["id"],
                "name": row["name"],
                "outstanding_balance": str(
                    from_kobo(balance)
                ),
                "currency": "NGN",
            })

        return {
            "business_id": business_id,
            "customer_count": len(customers),
            "total_outstanding": str(
                from_kobo(total_kobo)
            ),
            "currency": "NGN",
            "customers": customers,
        }

