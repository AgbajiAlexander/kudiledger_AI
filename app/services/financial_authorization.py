"""Proposed branch-financial policy. No operational route calls this module."""

from dataclasses import dataclass
from enum import Enum

from app.services.authorization import active_user, branch_role


class FinancialCapability(Enum):
    CUSTOMER_CREATE = "customer.create"
    CUSTOMER_READ = "customer.read"
    SALE_RECORD = "sale.record"
    REPAYMENT_RECORD = "repayment.record"
    REPAYMENT_READ = "repayment.read"
    EXPENSE_RECORD = "expense.record"
    EXPENSE_READ = "expense.read"
    ADJUSTMENT_RECORD = "adjustment.record"
    ADJUSTMENT_READ = "adjustment.read"
    REVERSAL_RECORD = "reversal.record"
    REVERSAL_READ = "reversal.read"
    STATEMENT_READ = "statement.read"
    DAILY_REPORT = "report.daily"
    TRANSACTION_LOOKUP = "transaction.lookup"
    RECEIPT_READ = "receipt.read"
    RECOVERY_READ_OWN = "recovery.read_own"
    RECOVERY_CHANGE_OWN = "recovery.change_own"
    BRANCH_EXPORT = "export.branch"


OPERATIONAL_READS = frozenset({
    FinancialCapability.CUSTOMER_READ, FinancialCapability.REPAYMENT_READ,
})
STAFF_RECORDING = frozenset({
    FinancialCapability.CUSTOMER_CREATE, FinancialCapability.SALE_RECORD,
    FinancialCapability.REPAYMENT_RECORD, FinancialCapability.EXPENSE_RECORD,
    FinancialCapability.RECOVERY_READ_OWN, FinancialCapability.RECOVERY_CHANGE_OWN,
})
REPORTING_READS = frozenset({
    FinancialCapability.EXPENSE_READ, FinancialCapability.ADJUSTMENT_READ,
    FinancialCapability.REVERSAL_READ, FinancialCapability.STATEMENT_READ,
    FinancialCapability.DAILY_REPORT, FinancialCapability.TRANSACTION_LOOKUP,
    FinancialCapability.RECEIPT_READ,
})
FINANCIAL_PERMISSIONS = {
    "OWNER": frozenset(FinancialCapability),
    "MANAGER": OPERATIONAL_READS | STAFF_RECORDING | REPORTING_READS,
    "CASHIER": OPERATIONAL_READS | STAFF_RECORDING,
    "ACCOUNTANT": OPERATIONAL_READS | REPORTING_READS | {FinancialCapability.BRANCH_EXPORT},
}


@dataclass(frozen=True)
class FinancialScope:
    user_id: str
    organization_id: str
    branch_id: str
    role: str


def require_financial_permission(db, token, organization_id, branch_id, capability):
    """Resolve a live mapped grant inside the caller's read or write transaction.

    Callers must begin before authorization and keep object reads/writes in
    the same transaction. Financial writers acquire BEGIN IMMEDIATE first.
    """
    if not db.in_transaction or not isinstance(capability, FinancialCapability):
        raise PermissionError("Financial permission unavailable")
    user_id = active_user(db, token)
    role = branch_role(db, user_id, organization_id, branch_id)
    if capability not in FINANCIAL_PERMISSIONS.get(role, ()):
        raise PermissionError("Access denied for this financial operation")
    return FinancialScope(user_id, organization_id, branch_id, role)
