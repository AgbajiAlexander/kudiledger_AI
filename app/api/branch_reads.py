"""Unmounted branch financial read adapters for isolated synthetic tests."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db.ledger import from_kobo
from app.services.financial_authorization import FinancialCapability as Cap
from app.services.financial_authorization import require_financial_permission


PREFIX = "/api/v1/organizations/{organization_id}/branches/{branch_id}"
bearer = HTTPBearer(auto_error=False)


def branch_read_router(ledger):
    """Build adapters. The production application factory never mounts this router."""
    router = APIRouter(prefix=PREFIX, include_in_schema=False)

    def read(credentials, organization_id, branch_id, capability, query, *, invalid_status=404):
        if credentials is None:
            raise HTTPException(status_code=401, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
        try:
            with ledger.connect() as db:
                db.execute("BEGIN")
                scope = require_financial_permission(db, credentials.credentials, organization_id, branch_id, capability)
                return query(db, scope)
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied") from None
        except ValueError:
            detail = "Record not found" if invalid_status == 404 else "Invalid report date"
            raise HTTPException(status_code=invalid_status, detail=detail) from None

    @router.get("/customers")
    def customers(organization_id: str, branch_id: str, credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return read(credentials, organization_id, branch_id, Cap.CUSTOMER_READ,
                    lambda db, scope: ledger._list_business_customers(db, scope.branch_id))

    @router.get("/customers/{customer_id}/balance")
    def balance(organization_id: str, branch_id: str, customer_id: str,
                credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return read(credentials, organization_id, branch_id, Cap.CUSTOMER_READ,
                    lambda db, scope: {"outstanding_balance": str(from_kobo(
                        ledger._balance_kobo(db, scope.branch_id, customer_id))), "currency": "NGN"})

    @router.get("/customers/{customer_id}/repayments")
    def repayments(organization_id: str, branch_id: str, customer_id: str,
                   credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        def query(db, scope):
            records = ledger.list_repayments(scope.branch_id, customer_id, _db=db)
            if scope.role == "CASHIER":
                return [{"amount": row["amount"], "created_at": row["created_at"]} for row in records]
            return records

        return read(credentials, organization_id, branch_id, Cap.REPAYMENT_READ, query)

    @router.get("/expenses")
    def expenses(organization_id: str, branch_id: str, credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        def query(db, scope):
            records = ledger._list_expenses(db, scope.branch_id)
            for row in records:
                del row["description"]
            return records

        return read(credentials, organization_id, branch_id, Cap.EXPENSE_READ, query)

    @router.get("/expenses/summary")
    def expense_summary(organization_id: str, branch_id: str,
                        credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return read(credentials, organization_id, branch_id, Cap.EXPENSE_READ,
                    lambda db, scope: ledger._expense_summary(db, scope.branch_id))

    @router.get("/customers/{customer_id}/statement")
    def statement(organization_id: str, branch_id: str, customer_id: str,
                  credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return read(credentials, organization_id, branch_id, Cap.STATEMENT_READ,
                    lambda db, scope: ledger._customer_statement(db, scope.branch_id, customer_id))

    @router.get("/reports/daily")
    def daily_report(organization_id: str, branch_id: str, report_date: str,
                     credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return read(credentials, organization_id, branch_id, Cap.DAILY_REPORT,
                    lambda db, scope: ledger._daily_summary(db, scope.branch_id, report_date), invalid_status=400)

    return router
