import base64
import hashlib
import hmac
import json
import os
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.services.account_mail import AccountMail
from app.services.login_guard import LoginGuard
from app.services.recovery import RecoveryConflict, RecoveryNotFound
from app.services.telemetry import StagingLedger, event


security = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    email: str
    password: str


class PasswordResetRequest(BaseModel):
    email: str = Field(max_length=254)


class AccountLinkRequest(BaseModel):
    token: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=12, max_length=1024)


class StaffBranchGrant(BaseModel):
    branch_id: str = Field(min_length=1, max_length=100)
    role: Literal["MANAGER", "CASHIER", "ACCOUNTANT"]


class StaffRoleChange(BaseModel):
    role: Literal["MANAGER", "CASHIER", "ACCOUNTANT"]


class StaffInvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    branches: list[StaffBranchGrant] = Field(min_length=1, max_length=50)


class StaffInvitationAcceptance(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    password: str | None = Field(default=None, min_length=12, max_length=1024)


class CustomerRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)


class SaleRequest(BaseModel):
    customer_id: str
    reference: str = Field(min_length=1, max_length=100)
    total: str
    paid: str
    confirmed: bool = False


class RepaymentRequest(BaseModel):
    customer_id: str
    reference: str = Field(min_length=1, max_length=100)
    amount: str
    confirmed: bool = False



class AdjustmentRequest(BaseModel):
    customer_id: str = Field(min_length=1)
    reference: str = Field(min_length=1, max_length=100)
    amount: str = Field(min_length=1, max_length=40)
    reason: str = Field(min_length=10, max_length=500)
    confirmed: bool = False



class SaleReversalRequest(BaseModel):
    sale_id: str = Field(min_length=1, max_length=100)
    reference: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=10, max_length=500)
    confirmed: bool = False



class ExpenseRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=3, max_length=500)
    amount: str = Field(min_length=1, max_length=40)
    confirmed: bool = False


class RecoverySale(SaleRequest):
    kind: Literal["sale"]
    customer_id: str = Field(min_length=1, max_length=100)
    total: str = Field(min_length=1, max_length=40)
    paid: str = Field(min_length=1, max_length=40)


class RecoveryRepayment(RepaymentRequest):
    kind: Literal["repayment"]
    customer_id: str = Field(min_length=1, max_length=100)
    amount: str = Field(min_length=1, max_length=40)


class RecoveryExpense(ExpenseRequest):
    kind: Literal["expense"]


class RecoveryAcknowledgement(BaseModel):
    transaction_id: str = Field(min_length=1, max_length=100)


class OperatorDecision(BaseModel):
    decision: Literal["retain_uncertain", "confirm_committed", "release_failed"]
    evidence_type: Literal["inconclusive", "ledger_match", "ledger_conflict", "prewrite_failure"]
    evidence_reference: str = Field(min_length=1, max_length=120)
    evidence_notes: str = Field(min_length=24, max_length=1000)
    confirmed: bool = False


RecoveryPayload = Annotated[
    RecoverySale | RecoveryRepayment | RecoveryExpense,
    Field(discriminator="kind"),
]


def origin_admitted(request, secret):
    supplied = request.headers.getlist("x-kudiledger-origin")
    return (len(supplied) == 1 and supplied[0].isascii()
            and hmac.compare_digest(supplied[0], secret))


def create_app(database_path=None, *, require_https=None, account_mail=None):
    app = FastAPI(
        title="KudiLedger AI",
        description="Financial record-keeping API for Nigerian SMEs",
        version="0.2.0",
    )

    db_path = database_path or os.environ.get(
        "KUDILEDGER_DB", "kudiledger_api.db"
    )

    if require_https is None:
        configured = os.environ.get("KUDILEDGER_REQUIRE_HTTPS", "0")
        if configured not in ("0", "1"):
            raise ValueError("KUDILEDGER_REQUIRE_HTTPS must be 0 or 1")
        require_https = configured == "1"

    origin_mode = os.environ.get("KUDILEDGER_ORIGIN_MODE")
    if origin_mode is None and not require_https:
        origin_mode = "local"
    origin_secret = os.environ.get("KUDILEDGER_ORIGIN_SECRET", "")
    if origin_mode not in ("local", "direct", "gateway"):
        raise ValueError("Set KUDILEDGER_ORIGIN_MODE to local, direct or gateway")
    if origin_mode == "local" and require_https:
        raise ValueError("Local origin mode cannot be used with HTTPS enforcement")
    if origin_mode == "direct" and not require_https:
        raise ValueError("Direct origin mode requires HTTPS enforcement")
    if origin_mode != "gateway" and origin_secret:
        raise ValueError("An origin credential requires gateway mode")
    if origin_mode == "gateway" and (not require_https or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", origin_secret)):
        raise ValueError("Gateway mode requires HTTPS enforcement and a valid origin credential")

    voice_demo = os.environ.get("KUDILEDGER_VOICE_DEMO") == "1" and not require_https
    ledger = StagingLedger(db_path)
    login_guard = LoginGuard(ledger)
    mail = account_mail if account_mail is not None else AccountMail.from_environment()

    financial_posts = {
        "/api/v1/businesses/{business_id}/" + endpoint
        for endpoint in ("sales", "repayments", "expenses", "adjustments",
                         "sale-reversals", "recovery/{attempt_id}/submit")
    }

    @app.middleware("http")
    async def response_safeguards(request, call_next):
        started = time.monotonic()
        request_id = uuid4().hex
        secure = request.url.scheme == "https"
        if require_https and not secure:
            response = JSONResponse({"detail": "HTTPS is required"}, status_code=400)
        elif origin_mode == "gateway" and not origin_admitted(request, origin_secret):
            response = JSONResponse({"detail": "Origin access denied"}, status_code=403)
        else:
            try:
                response = await call_next(request)
            except Exception:
                # Exception messages can contain submitted values.
                response = JSONResponse({"detail": "Request could not be completed"}, status_code=500)
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        status = response.status_code
        financial = {}
        if request.method == "POST" and route in financial_posts:
            if status >= 500:
                await run_in_threadpool(ledger.note_failed_write)
                financial["financial_outcome"] = "operational_failure"
            elif status in (400, 409, 422):
                financial["financial_outcome"] = "request_rejected"
            else:
                outcome = getattr(request.state, "financial_outcome", None)
                if outcome:
                    financial["financial_outcome"] = outcome
        if route != "/health" or status >= 400:
            event("http_request", request_id=request_id, route=route,
                  method=request.method if request.method in ("GET", "POST", "DELETE", "HEAD") else "other",
                  status=status, elapsed_ms=round((time.monotonic() - started) * 1000), **financial)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if require_https and secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if origin_mode == "gateway" or request.url.path.startswith("/api/v1/") or request.url.path == "/app":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, error):
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {key: item[key] for key in ("loc", "msg", "type")}
                    for item in error.errors()
                ],
            },
        )

    def require_token(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None,
            Depends(security),
        ],
    ):
        if credentials is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = credentials.credentials

        if not ledger.is_active_session(token):
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired authentication token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        return token

    def run_protected(operation):
        try:
            return operation()
        except PermissionError:
            raise HTTPException(
                status_code=403,
                detail="Access denied",
            ) from None
        except RecoveryNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from None
        except RecoveryConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail=str(error),
            ) from None

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "application": "KudiLedger AI",
            "version": "0.2.0",
        }

    @app.post("/api/v1/auth/login")
    def login(payload: LoginRequest, request: Request):
        email = payload.email
        limit_client(request, "login", 60)

        if len(email) > 254 or len(payload.password) > 1024:
            raise HTTPException(
                status_code=401,
                detail="Invalid credentials",
            )

        if not login_guard.allowed(email):
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts. Try again later.",
                headers={"Retry-After": "900"},
            )

        try:
            token = ledger.login(email, payload.password)
        except ValueError:
            login_guard.failed(email)
            raise HTTPException(
                status_code=401,
                detail="Invalid credentials",
            ) from None

        login_guard.succeeded(email)

        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": 43200,
        }

    def limit_client(request, operation, limit):
        client = request.client.host if request.client else "unknown"
        if not ledger.allow_auth(operation, client, limit, 900):
            raise HTTPException(
                status_code=429, detail="Too many attempts. Try again later.",
                headers={"Retry-After": "900"},
            )

    def send_password_reset(email):
        token = None
        try:
            if mail.permits(email):
                token = ledger.request_password_reset(email)
                if token:
                    mail.send("reset", email, token)
        except Exception:
            event("account_mail_delivery_failed", purpose="reset")
            if token:
                try:
                    ledger.fail_account_link_delivery("reset", token)
                except Exception:
                    event("account_mail_audit_unavailable", purpose="reset")

    @app.post("/api/v1/auth/password-reset", status_code=202)
    def start_password_reset(payload: PasswordResetRequest, request: Request, tasks: BackgroundTasks):
        limit_client(request, "reset-request", 8)
        email = payload.email.strip().casefold()
        if ledger.allow_auth("reset-recipient", email, 3, 3600):
            tasks.add_task(send_password_reset, email)
        return {"message": "If an account can receive a reset, check its inbox."}

    @app.post("/api/v1/auth/password-reset/complete")
    def complete_password_reset(payload: AccountLinkRequest, request: Request):
        limit_client(request, "reset-complete", 12)
        run_protected(lambda: ledger.consume_account_link("reset", payload.token, payload.password))
        return {"message": "Password updated. Sign in again."}

    @app.post("/api/v1/auth/invite/complete")
    def complete_invite(payload: AccountLinkRequest, request: Request):
        limit_client(request, "invite-complete", 12)
        run_protected(lambda: ledger.consume_account_link("invite", payload.token, payload.password))
        return {"message": "Email verified. Sign in to KudiLedger."}

    def require_staff_capture():
        if mail.mode != "capture":
            raise HTTPException(status_code=403, detail="Staff invitation capture is unavailable")

    @app.post("/api/v1/organizations/{organization_id}/staff-invitations", status_code=201)
    def issue_staff_invitation(
        organization_id: str, payload: StaffInvitationRequest, request: Request,
        token: str = Depends(require_token),
    ):
        require_staff_capture()
        limit_client(request, "staff-invitation-issue", 30)
        email = run_protected(lambda: ledger.normalize_email(payload.email))
        invitation_id, secret = run_protected(lambda: ledger.issue_staff_invitation(
            token, organization_id, email, [(item.branch_id, item.role) for item in payload.branches],
        ))
        try:
            mail.send("staff-invite", email, secret)
        except (OSError, ValueError):
            ledger.fail_staff_invitation_delivery(organization_id, invitation_id)
            raise HTTPException(status_code=503, detail="Could not capture the invitation") from None
        return {"id": invitation_id}

    @app.post("/api/v1/auth/staff-invitations/accept")
    def accept_staff_invitation(
        payload: StaffInvitationAcceptance, request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(security),
    ):
        require_staff_capture()
        limit_client(request, "staff-invitation-accept", 20)
        if credentials is None and "authorization" in request.headers:
            raise HTTPException(status_code=401, detail="Invalid authentication")
        run_protected(lambda: ledger.accept_staff_invitation(
            payload.token, token=credentials.credentials if credentials else None, password=payload.password,
        ))
        return {"status": "accepted"}

    @app.delete("/api/v1/organizations/{organization_id}/staff-invitations/{invitation_id}", status_code=204)
    def revoke_staff_invitation(
        organization_id: str, invitation_id: str, request: Request, token: str = Depends(require_token),
    ):
        require_staff_capture()
        limit_client(request, "staff-invitation-revoke", 30)
        run_protected(lambda: ledger.revoke_staff_invitation(token, organization_id, invitation_id))
        return Response(status_code=204)

    staff_path = "/api/v1/organizations/{organization_id}/staff"
    staff_member = staff_path + "/{user_id}"
    staff_branch = staff_member + "/branches/{branch_id}"

    @app.get(staff_path)
    def list_organization_staff(
        organization_id: str, response: Response, token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.list_organization_staff(token, organization_id))

    @app.post(staff_member + "/branches", status_code=204)
    def assign_staff_branch(
        organization_id: str, user_id: str, payload: StaffBranchGrant,
        request: Request, token: str = Depends(require_token),
    ):
        limit_client(request, "staff-permission-write", 60)
        run_protected(lambda: ledger.assign_staff_branch(
            token, organization_id, user_id, payload.branch_id, payload.role,
        ))
        return Response(status_code=204)

    @app.patch(staff_branch, status_code=204)
    def change_staff_branch_role(
        organization_id: str, user_id: str, branch_id: str, payload: StaffRoleChange,
        request: Request, token: str = Depends(require_token),
    ):
        limit_client(request, "staff-permission-write", 60)
        run_protected(lambda: ledger.change_staff_branch_role(token, organization_id, user_id, branch_id, payload.role))
        return Response(status_code=204)

    @app.delete(staff_branch, status_code=204)
    def revoke_staff_branch(
        organization_id: str, user_id: str, branch_id: str, request: Request, token: str = Depends(require_token),
    ):
        limit_client(request, "staff-permission-write", 60)
        run_protected(lambda: ledger.revoke_staff_branch(token, organization_id, user_id, branch_id))
        return Response(status_code=204)

    @app.post(staff_branch + "/reassign", status_code=204)
    def reassign_staff_branch(
        organization_id: str, user_id: str, branch_id: str, payload: StaffBranchGrant,
        request: Request, token: str = Depends(require_token),
    ):
        limit_client(request, "staff-permission-write", 60)
        run_protected(lambda: ledger.reassign_staff_branch(
            token, organization_id, user_id, branch_id, payload.branch_id, payload.role,
        ))
        return Response(status_code=204)

    @app.delete(staff_member, status_code=204)
    def revoke_staff_membership(
        organization_id: str, user_id: str, request: Request, token: str = Depends(require_token),
    ):
        limit_client(request, "staff-permission-write", 60)
        run_protected(lambda: ledger.revoke_staff_membership(token, organization_id, user_id))
        return Response(status_code=204)

    @app.post("/api/v1/auth/logout")
    def logout(token: str = Depends(require_token)):
        ledger.logout(token)
        return {"message": "Logged out"}

    @app.post(
        "/api/v1/businesses/{business_id}/customers",
        status_code=201,
    )
    def create_customer(
        business_id: str,
        payload: CustomerRequest,
        token: str = Depends(require_token),
    ):
        customer_id = run_protected(
            lambda: ledger.add_customer(
                token, business_id, payload.name
            )
        )
        return {"id": customer_id, "name": payload.name}

    @app.post(
        "/api/v1/businesses/{business_id}/sales",
        status_code=201,
    )
    def create_sale(
        business_id: str,
        payload: SaleRequest,
        token: str = Depends(require_token),
    ):
        sale_id = run_protected(
            lambda: ledger.add_sale(
                token,
                business_id,
                payload.customer_id,
                payload.reference,
                payload.total,
                payload.paid,
                confirmed=payload.confirmed,
            )
        )
        return {"id": sale_id, "status": "CONFIRMED"}

    @app.post(
        "/api/v1/businesses/{business_id}/repayments",
        status_code=201,
    )
    def create_repayment(
        business_id: str,
        payload: RepaymentRequest,
        token: str = Depends(require_token),
    ):
        repayment_id = run_protected(
            lambda: ledger.add_repayment(
                token,
                business_id,
                payload.customer_id,
                payload.reference,
                payload.amount,
                confirmed=payload.confirmed,
            )
        )
        return {
            "id": repayment_id,
            "status": "CONFIRMED",
        }

    @app.get(
        "/api/v1/businesses/{business_id}/customers/"
        "{customer_id}/balance"
    )
    def get_balance(
        business_id: str,
        customer_id: str,
        token: str = Depends(require_token),
    ):
        amount = run_protected(
            lambda: ledger.get_balance(
                token, business_id, customer_id
            )
        )
        return {
            "customer_id": customer_id,
            "balance_naira": str(amount.quantize(
                Decimal("0.01")
            )),
            "currency": "NGN",
        }

    @app.get(
        "/api/v1/businesses/{business_id}/customers/"
        "{customer_id}/repayments"
    )
    def get_repayments(
        business_id: str,
        customer_id: str,
        token: str = Depends(require_token),
    ):
        records = run_protected(
            lambda: ledger.get_repayments(
                token, business_id, customer_id
            )
        )
        return [
            {
                **item,
                "amount": str(
                    item["amount"].quantize(Decimal("0.01"))
                ),
            }
            for item in records
        ]


    @app.post(
        "/api/v1/businesses/{business_id}/adjustments",
        status_code=201,
    )
    def create_adjustment(
        business_id: str,
        payload: AdjustmentRequest,
        token: str = Depends(require_token),
    ):
        adjustment_id = run_protected(
            lambda: ledger.adjust_customer_balance(
                token,
                business_id,
                payload.customer_id,
                payload.reference,
                payload.amount,
                payload.reason,
                confirmed=payload.confirmed,
            )
        )

        return {
            "id": adjustment_id,
            "status": "CONFIRMED",
        }

    @app.get(
        "/api/v1/businesses/{business_id}/customers/"
        "{customer_id}/adjustments"
    )
    def list_adjustments(
        business_id: str,
        customer_id: str,
        token: str = Depends(require_token),
    ):
        records = run_protected(
            lambda: ledger.get_adjustments(
                token,
                business_id,
                customer_id,
            )
        )

        return [
            {
                **item,
                "amount": str(
                    item["amount"].quantize(Decimal("0.01"))
                ),
            }
            for item in records
        ]


    @app.post(
        "/api/v1/businesses/{business_id}/sale-reversals",
        status_code=201,
    )
    def create_sale_reversal(
        business_id: str,
        payload: SaleReversalRequest,
        token: str = Depends(require_token),
    ):
        reversal_id = run_protected(
            lambda: ledger.reverse_unpaid_sale(
                token,
                business_id,
                payload.sale_id,
                payload.reference,
                payload.reason,
                confirmed=payload.confirmed,
            )
        )

        return {
            "id": reversal_id,
            "sale_id": payload.sale_id,
            "status": "CONFIRMED",
        }

    @app.get(
        "/api/v1/businesses/{business_id}/sale-reversals"
    )
    def get_sale_reversals(
        business_id: str,
        token: str = Depends(require_token),
    ):
        records = run_protected(
            lambda: ledger.list_sale_reversals(
                token, business_id
            )
        )

        return [
            {
                **record,
                "amount": str(
                    record["amount"].quantize(
                        Decimal("0.01")
                    )
                ),
            }
            for record in records
        ]


    @app.get(
        "/api/v1/businesses/{business_id}/customers/"
        "{customer_id}/statement"
    )
    def get_customer_statement(
        business_id: str,
        customer_id: str,
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.customer_statement(
                token, business_id, customer_id
            )
        )


    @app.post("/api/v1/businesses/{business_id}/transaction-drafts")
    async def draft_transaction(business_id: str, request: Request, token: str = Depends(require_token)):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(status_code=413, detail="Draft request is too large")
            body.extend(chunk)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            raise HTTPException(status_code=422, detail="Enter one transaction description") from None
        if (type(payload) is not dict or set(payload) != {"text"} or type(payload["text"]) is not str
                or not 1 <= len(payload["text"]) <= 500 or not payload["text"].strip()):
            raise HTTPException(status_code=422, detail="Enter 1 to 500 characters")
        return await run_in_threadpool(
            run_protected, lambda: ledger.draft_business_transaction(token, business_id, payload["text"])
        )

    @app.get("/api/v1/businesses/{business_id}/customers")
    def list_business_customers(
        business_id: str,
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.list_business_customers(
                token, business_id
            )
        )


    @app.post(
        "/api/v1/businesses/{business_id}/expenses",
        status_code=201,
    )
    def create_expense(
        business_id: str,
        payload: ExpenseRequest,
        token: str = Depends(require_token),
    ):
        expense_id = run_protected(
            lambda: ledger.record_expense(
                token,
                business_id,
                payload.reference,
                payload.category,
                payload.description,
                payload.amount,
                confirmed=payload.confirmed,
            )
        )

        return {
            "id": expense_id,
            "status": "CONFIRMED",
        }

    @app.get("/api/v1/businesses/{business_id}/expenses")
    def list_business_expenses(
        business_id: str,
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.list_expenses(
                token, business_id
            )
        )

    @app.get("/api/v1/businesses/{business_id}/expenses/summary")
    def get_expense_summary(
        business_id: str,
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.expense_summary(
                token, business_id
            )
        )


    @app.get(
        "/api/v1/businesses/{business_id}/reports/daily"
    )
    def get_daily_business_report(
        business_id: str,
        report_date: str,
        token: str = Depends(require_token),
    ):
        """Return activity for an Africa/Lagos date and current outstanding debt."""
        if len(report_date) > 32:
            raise HTTPException(
                status_code=400,
                detail="Invalid report date",
            )

        return run_protected(
            lambda: ledger.daily_summary(
                token,
                business_id,
                report_date,
            )
        )


    @app.get("/app", include_in_schema=False)
    def trader_dashboard(request: Request):
        source = (
            Path(__file__).resolve().parents[1]
            / "web" / "index.html"
        ).read_text(encoding="utf-8")
        loopback = {"127.0.0.1", "::1", "localhost"}
        demo = (voice_demo and request.client is not None and request.client.host in loopback
                and request.url.hostname in loopback)
        if demo:
            source = source.replace('id="voice-demo" hidden', 'id="voice-demo" data-enabled hidden', 1)
        policy = ["default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'",
                  "base-uri 'none'", "form-action 'self'"]
        for tag in ("script", "style"):
            blocks = re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", source, re.DOTALL)
            digests = [
                "'sha256-" + base64.b64encode(hashlib.sha256(block.encode()).digest()).decode() + "'"
                for block in blocks
            ]
            policy.append(f"{tag}-src " + (" ".join(digests) or "'none'"))
        return HTMLResponse(source, headers={
            "Content-Security-Policy": "; ".join(policy),
            "Permissions-Policy": "microphone=(self)" if demo else "microphone=()",
        })


    @app.get("/api/v1/auth/organizations")
    def get_my_organizations(response: Response, token: str = Depends(require_token)):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.list_my_organizations(token))

    @app.get("/api/v1/organizations/{organization_id}/branches")
    def get_organization_branches(
        organization_id: str, response: Response, token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.list_organization_branches(token, organization_id))

    @app.get("/api/v1/auth/businesses")
    def get_my_businesses(
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.list_my_businesses(token)
        )


    @app.get(
        "/api/v1/businesses/{business_id}/transactions/lookup"
    )
    def lookup_existing_transaction(
        business_id: str,
        kind: str,
        reference: str,
        token: str = Depends(require_token),
    ):
        return run_protected(
            lambda: ledger.lookup_transaction(
                token,
                business_id,
                kind,
                reference,
            )
        )

    @app.get("/api/v1/businesses/{business_id}/receipts")
    def get_transaction_receipt(
        business_id: str,
        kind: str,
        response: Response,
        transaction_id: str | None = None,
        reference: str | None = None,
        token: str = Depends(require_token),
    ):
        """Read a committed receipt by kind and either transaction ID or reference."""
        receipt = run_protected(
            lambda: ledger.transaction_receipt(
                token, business_id, kind, transaction_id, reference
            )
        )
        if receipt is None:
            raise HTTPException(status_code=404, detail="Receipt not found")
        response.headers["Cache-Control"] = "no-store"
        return receipt

    recovery_path = "/api/v1/businesses/{business_id}/recovery"

    @app.get(recovery_path)
    def list_recovery(business_id: str, response: Response, token: str = Depends(require_token)):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.list_recovery(token, business_id))

    @app.post(recovery_path, status_code=201)
    def prepare_recovery(
        business_id: str, payload: RecoveryPayload, response: Response,
        attempt_id: UUID | None = None,
        token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.prepare_recovery(
            token, business_id, payload.kind, payload.model_dump(exclude={"kind"}),
            attempt_id=str(attempt_id) if attempt_id else None,
        ))

    @app.post(recovery_path + "/{attempt_id}/submit")
    def submit_recovery(
        business_id: str, attempt_id: str, response: Response, request: Request,
        token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        result = run_protected(lambda: ledger.submit_recovery(token, business_id, attempt_id))
        if result["status"] in ("rejected", "conflict"):
            request.state.financial_outcome = "request_rejected"
        return result

    @app.post(recovery_path + "/{attempt_id}/check")
    def check_recovery(
        business_id: str, attempt_id: str, response: Response,
        token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.check_recovery(token, business_id, attempt_id))

    @app.post(recovery_path + "/{attempt_id}/acknowledge")
    def acknowledge_recovery(
        business_id: str, attempt_id: str, payload: RecoveryAcknowledgement,
        response: Response, token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        return run_protected(lambda: ledger.acknowledge_recovery(
            token, business_id, attempt_id, payload.transaction_id,
        ))

    @app.delete(recovery_path + "/{attempt_id}")
    def clear_recovery(
        business_id: str, attempt_id: str, response: Response,
        action: Literal["cancel", "dismiss"],
        token: str = Depends(require_token),
    ):
        response.headers["Cache-Control"] = "no-store"
        run_protected(lambda: ledger.clear_recovery(
            token, business_id, attempt_id, cancel=action == "cancel",
        ))
        return {"status": "cleared"}

    operator_path = "/api/v1/businesses/{business_id}/operator/recovery"

    @app.get(operator_path)
    def list_operator_recovery(
        business_id: str, reference: Annotated[str | None, Query(max_length=100)] = None,
        token: str = Depends(require_token),
    ):
        return run_protected(lambda: ledger.list_operator_recovery(
            token, business_id, reference.strip() if reference else None,
        ))

    @app.post(operator_path + "/{attempt_id}/decisions", status_code=201)
    def decide_operator_recovery(
        business_id: str, attempt_id: str, payload: OperatorDecision,
        token: str = Depends(require_token),
    ):
        return run_protected(lambda: ledger.decide_recovery(
            token, business_id, attempt_id, **payload.model_dump(),
        ))

    @app.get(operator_path + "/{attempt_id}/audit")
    def get_operator_recovery_audit(
        business_id: str, attempt_id: str, token: str = Depends(require_token),
    ):
        return run_protected(lambda: ledger.operator_recovery_audit(token, business_id, attempt_id))

    return app


def __getattr__(name):
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # Resolve the legacy ASGI target without initializing it on factory imports.
    app = create_app()
    globals()["app"] = app
    return app
