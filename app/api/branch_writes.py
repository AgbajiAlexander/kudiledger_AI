"""Synthetic-only transactional branch writes. The standard app never mounts them."""

import json
import sqlite3
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from app.api.branch_reads import PREFIX
from app.services.financial_authorization import FinancialCapability as Cap
from app.services.financial_authorization import require_financial_permission
from app.services.recovery import RecoveryConflict, RecoveryNotFound


OPERATIONS = {"sale": Cap.SALE_RECORD, "repayment": Cap.REPAYMENT_RECORD, "expense": Cap.EXPENSE_RECORD}
bearer = HTTPBearer(auto_error=False)


class Customer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=150)


class FinancialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reference: str = Field(min_length=1, max_length=100)
    confirmed: bool


class Sale(FinancialRequest):
    customer_id: str = Field(min_length=1, max_length=100)
    total: str = Field(min_length=1, max_length=40)
    paid: str = Field(min_length=1, max_length=40)


class Repayment(FinancialRequest):
    customer_id: str = Field(min_length=1, max_length=100)
    amount: str = Field(min_length=1, max_length=40)


class Expense(FinancialRequest):
    amount: str = Field(min_length=1, max_length=40)
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=3, max_length=500)


EVIDENCE_MODELS = {"sale": Sale, "repayment": Repayment, "expense": Expense}


def _evidence_payload(row, organization_id):
    try:
        payload = json.loads(row["payload"])
    except (ValueError, TypeError):
        raise RecoveryConflict() from None
    if not isinstance(payload, dict):
        raise RecoveryConflict()
    if payload.get("_gated") != organization_id:
        raise RecoveryNotFound()
    try:
        transaction_id = payload.pop("_transaction_id", None)
        if not isinstance(transaction_id, str) or str(UUID(transaction_id)) != transaction_id:
            raise ValueError()
        payload.pop("_gated")
        request = EVIDENCE_MODELS[row["kind"]].model_validate(payload)
        if not request.confirmed or request.reference != row["reference"]:
            raise ValueError()
    except (ValueError, KeyError):
        raise RecoveryConflict() from None
    return {**payload, "_transaction_id": transaction_id}


def _attempt(db, scope, attempt_id):
    row = db.execute(
        "SELECT * FROM recovery_attempts WHERE id=? AND business_id=? AND user_id=? AND stage='verified'",
        (str(attempt_id), scope.branch_id, scope.user_id),
    ).fetchone()
    if row is None:
        raise RecoveryNotFound()
    return row, _evidence_payload(row, scope.organization_id)


def _verify_commit(ledger, db, row, payload):
    transaction_id = payload.get("_transaction_id")
    item = ledger._find_transaction(db, row["business_id"], row["kind"], transaction_id, by_id=True)
    if not item or item["reference"] != row["reference"] or not ledger._matches(row["kind"], payload, item):
        raise RecoveryConflict()
    return {"id": transaction_id, "status": "committed"}


def verify_gated_attempt_snapshot(ledger, db, organization_id, branch_id, attempt_id):
    """Verify evidence with an already-authorized host snapshot; never exposed over HTTP."""
    if not db.in_transaction:
        raise ValueError("A read snapshot is required")
    row = db.execute(
        "SELECT * FROM recovery_attempts WHERE id=? AND business_id=? AND stage='verified'",
        (str(attempt_id), branch_id),
    ).fetchone()
    if row is None:
        raise RecoveryNotFound()
    return _verify_commit(ledger, db, row, _evidence_payload(row, organization_id))


def _mutate(ledger, db, branch, kind, data):
    if kind == "sale":
        return ledger.record_sale(branch, data["customer_id"], data["reference"], data["total"],
                                  data["paid"], confirmed=data["confirmed"], _db=db)
    if kind == "repayment":
        return ledger.record_repayment(branch, data["customer_id"], data["reference"], data["amount"],
                                       confirmed=data["confirmed"], _db=db)
    if kind == "expense":
        return ledger._record_expense(db, branch, data["reference"], data["category"], data["description"],
                                      data["amount"], data["confirmed"])
    raise ValueError("Unsupported financial operation")


def _save_authorized(ledger, db, scope, attempt_id, kind, payload, *, replay=None, customer_requests=None):
    if not db.in_transaction:
        raise PermissionError("A writer transaction is required")
    if customer_requests is not None:
        customer_requests.reject_financial_key(db, attempt_id)
    if replay is not None:
        retry = replay.lookup(ledger, db, scope, attempt_id, kind=kind, payload=payload)
        if retry is not None:
            return {"id": retry["id"]}
        replay.require_new(db, attempt_id)
    elif db.execute("SELECT 1 FROM recovery_attempts WHERE id=?", (str(attempt_id),)).fetchone():
        try:
            row, previous = _attempt(db, scope, attempt_id)
        except RecoveryNotFound:
            raise RecoveryConflict() from None
        if row["kind"] != kind or {key: previous.get(key) for key in payload} != payload:
            raise RecoveryConflict()
        return {"id": _verify_commit(ledger, db, row, previous)["id"]}
    transaction_id = _mutate(ledger, db, scope.branch_id, kind, payload)
    db.execute(
        """INSERT INTO recovery_attempts(id, business_id, user_id, kind, reference, payload, stage)
           VALUES (?, ?, ?, ?, ?, ?, 'verified')""",
        (str(attempt_id), scope.branch_id, scope.user_id, kind, payload["reference"],
         json.dumps({**payload, "_gated": scope.organization_id, "_transaction_id": transaction_id})),
    )
    if replay is not None:
        replay.record(ledger, db, scope, attempt_id, kind, payload, transaction_id)
    return {"id": transaction_id}


def branch_write_router(ledger, *, replay=None, customer_requests=None):
    router = APIRouter(prefix=PREFIX, include_in_schema=False)

    def execute(credentials, organization, branch, capability, operation, *, writer=True):
        if credentials is None:
            raise HTTPException(status_code=401, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
        token = credentials.credentials
        try:
            with ledger.connect() as db:
                db.execute("BEGIN IMMEDIATE" if writer else "BEGIN")
                scope = require_financial_permission(db, token, organization, branch, capability)
                return operation(db, scope, token)
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied") from None
        except RecoveryNotFound:
            raise HTTPException(status_code=404, detail="Record not found") from None
        except RecoveryConflict:
            raise HTTPException(status_code=409, detail="Transaction attempt conflicts") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="Financial request rejected") from None

    def save(credentials, org, branch, attempt_id, kind, request):
        capability = OPERATIONS[kind]
        payload = request.model_dump()
        payload["reference"] = payload["reference"].strip()

        def operation(db, scope, token):
            require_financial_permission(db, token, scope.organization_id, scope.branch_id, Cap.RECOVERY_CHANGE_OWN)
            return _save_authorized(ledger, db, scope, attempt_id, kind, payload,
                                    replay=replay, customer_requests=customer_requests)

        return execute(credentials, org, branch, capability, operation)

    @router.post("/customers", status_code=201)
    def customer(organization_id: str, branch_id: str, payload: Customer,
                 credentials: HTTPAuthorizationCredentials = Depends(bearer),
                 idempotency_key: list[str] | None = Header(default=None, alias="Idempotency-Key")):
        def create(db, scope, _):
            if customer_requests is not None:
                result = customer_requests.create(ledger, db, scope, idempotency_key, payload)
                return {"id": result.customer_id}
            return {"id": ledger.create_customer(scope.branch_id, payload.name, _db=db)}

        try:
            return execute(credentials, organization_id, branch_id, Cap.CUSTOMER_CREATE, create)
        except (sqlite3.Error, OSError):
            if customer_requests is None:
                raise
            raise HTTPException(status_code=503, detail="Customer request storage unavailable") from None

    @router.post("/sales", status_code=201)
    def sale(organization_id: str, branch_id: str, attempt_id: UUID, payload: Sale,
             credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return save(credentials, organization_id, branch_id, attempt_id, "sale", payload)

    @router.post("/repayments", status_code=201)
    def repayment(organization_id: str, branch_id: str, attempt_id: UUID, payload: Repayment,
                  credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return save(credentials, organization_id, branch_id, attempt_id, "repayment", payload)

    @router.post("/expenses", status_code=201)
    def expense(organization_id: str, branch_id: str, attempt_id: UUID, payload: Expense,
                credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        return save(credentials, organization_id, branch_id, attempt_id, "expense", payload)

    @router.get("/recovery/{attempt_id}")
    def check(organization_id: str, branch_id: str, attempt_id: UUID,
              credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        def operation(db, scope, token):
            if replay is not None:
                def authorize_kind(kind):
                    require_financial_permission(db, token, scope.organization_id, scope.branch_id, OPERATIONS[kind])

                retry = replay.lookup(ledger, db, scope, attempt_id, authorize_kind=authorize_kind)
                if retry is None:
                    raise RecoveryConflict()
                return retry
            row, payload = _attempt(db, scope, attempt_id)
            require_financial_permission(db, token, scope.organization_id, scope.branch_id, OPERATIONS[row["kind"]])
            return _verify_commit(ledger, db, row, payload)

        return execute(credentials, organization_id, branch_id, Cap.RECOVERY_READ_OWN, operation, writer=False)

    return router
