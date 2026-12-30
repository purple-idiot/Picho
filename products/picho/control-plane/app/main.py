"""Picho Hosting control-plane service for PH-01, PH-02 and PH-03."""

import asyncio
import logging
import os
import smtplib
import time
from pathlib import Path
from uuid import UUID

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.domain_connections import router as domain_connections_router
from app.domain_dns import router as domain_dns_router
from app.domain_activation import router as domain_activation_router
from app.customer_domain_dns import router as customer_domain_dns_router
from app.domain_dns_recovery import router as domain_dns_recovery_router
from app.dns_diagnostics import router as dns_diagnostics_router
from app.brevo_domains import router as brevo_domains_router
from app.mail_admin import router as mail_router
from app.mail_dns import router as mail_dns_router
from app import cloudflare_dns

from app.auth import (
    TOKEN_TTL_SECONDS,
    auth_config,
    authenticate_bootstrap_user,
    current_identity,
    issue_access_token,
    verify_access_token,
)
from app.deployments import (create_deployment, get_deployment, list_deployments, list_all_deployments, count_all_deployments, update_deployment, cancel_deployment, retry_deployment, list_deployment_events)
from app.customers import (authenticate_customer, create_customer, create_customer_pending_verification, create_pending_customer_verification_for_email, verify_customer_email_token, create_password_reset_for_email, reset_customer_password, create_site, update_site, delete_empty_site, transition_site_status, list_sites, list_customers, list_tenants, list_all_sites, get_workspace)
from app.schemas import DeploymentRequest
from app.releases import MAX_ARCHIVE_BYTES, list_releases, select_release, store_release
from app.domains import create_domain, list_domains, list_all_domains, verify_domain, regenerate_domain_token, delete_pending_domain, reassign_customer_domain, disable_customer_domain, delete_disabled_domain, admin_delete_domain
from app.publishing import enqueue_publication, publication_status, rollback_release
from app.security import (
    enforce_login_rate_limit, enforce_registration_rate_limit,
    enforce_verification_resend_rate_limit, enforce_password_reset_rate_limit,
    enforce_mfa_challenge_rate_limit,
)
from app.sessions import create_session, revoke_session, revoke_all_sessions, list_sessions
from app.account_lifecycle import set_customer_account_status
from app.email_delivery import send_verification_email, send_password_reset_email
from app.mfa import (
    begin_mfa_enrollment, confirm_mfa_enrollment, disable_mfa,
    mfa_is_enabled, mfa_status, register_mfa_challenge, verify_mfa_factor,
)
from app.tickets import (create_ticket, list_customer_tickets, list_admin_tickets, get_ticket, add_ticket_reply, update_ticket)
from app.support_operations import notification_summary, list_notifications, retry_dead_notification
from app.support_sla_dashboard import sla_dashboard_summary, list_sla_tickets, sla_ticket_audit
from app.support_sla_rules import list_sla_rules, save_sla_rule, list_sla_rule_audit
from app.live_chat import (create_or_get_customer_conversation, get_live_chat_conversation, list_live_chat_conversations, issue_live_chat_socket_ticket, consume_live_chat_socket_ticket, list_live_chat_messages_after, add_live_chat_message, update_live_chat_conversation)

logger = logging.getLogger("picho.auth")

app = FastAPI(
    title="Picho Hosting Control Plane",
    version="0.6.0",
    description=(
        "Picho control plane for customer workspaces, static release publication, verified domains and managed TLS. "
        "Customer code execution and dynamic runtimes are not enabled."
    ),
)


class TokenRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)


class CustomerEmailRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PasswordResetComplete(BaseModel):
    token: str = Field(min_length=32, max_length=256)
    password: str = Field(min_length=12, max_length=256)


class MfaChallengeRequest(BaseModel):
    challenge_token: str = Field(min_length=32, max_length=8192)
    code: str = Field(min_length=6, max_length=32)


class MfaEnrollmentRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)


class MfaCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class MfaDisableRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=32)


class CustomerAccountStatusRequest(BaseModel):
    status: str = Field(pattern=r"^(active|suspended|closed)$")
    reason: str = Field(min_length=3, max_length=500)


class CustomerRegistration(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=256)
    workspace_name: str = Field(min_length=2, max_length=100)
    workspace_slug: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
    hosting_plan_slug: str = Field(default="picho-test-shared", pattern=r"^picho-test-shared$")


class CloudflareDnsRecordRequest(BaseModel):
    type: str = Field(pattern=r"^(A|AAAA|CNAME|TXT|MX)$")
    name: str = Field(min_length=1, max_length=253)
    content: str = Field(min_length=1, max_length=4096)
    ttl: int = Field(default=1, ge=1, le=86400)
    proxied: bool = False
    priority: int | None = Field(default=None, ge=0, le=65535)


class DomainRequest(BaseModel):
    site_id: UUID | None = None
    hostname: str = Field(min_length=3, max_length=253)

class DomainUpdateRequest(BaseModel):
    site_id: UUID


class SiteRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    slug: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
    plan: str = Field(default="shared", pattern=r"^(shared|dedicated)$")

class SiteUpdateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    slug: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
    plan: str = Field(pattern=r"^(shared|dedicated)$")


class TicketCreateRequest(BaseModel):
    subject: str = Field(min_length=5, max_length=160)
    category: str = Field(pattern=r"^(website|domain|billing|account|technical|other)$")
    priority: str = Field(default="normal", pattern=r"^(low|normal|high)$")
    body: str = Field(min_length=1, max_length=10000)


class TicketReplyRequest(BaseModel):
    body: str = Field(min_length=1, max_length=10000)


class AdminTicketReplyRequest(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    internal_note: bool = False


class TicketUpdateRequest(BaseModel):
    status: str | None = Field(default=None, pattern=r"^(open|in_progress|waiting_customer|resolved|closed)$")
    priority: str | None = Field(default=None, pattern=r"^(low|normal|high|urgent)$")
    assigned_to: str | None = Field(default=None, max_length=254)


class SupportSlaRuleRequest(BaseModel):
    priority: str = Field(pattern=r"^(low|normal|high|urgent)$")
    metric: str = Field(pattern=r"^(response|resolution)$")
    trigger_type: str = Field(pattern=r"^(before_deadline|after_breach)$")
    threshold_business_minutes: int = Field(ge=1, le=525600)
    escalation_level: int = Field(ge=1, le=10)
    enabled: bool = True


class LiveChatUpdateRequest(BaseModel):
    status: str | None = Field(default=None, pattern=r"^(open|active|waiting_customer|closed)$")
    assigned_to: str | None = Field(default=None, max_length=254)


def customer_identity(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "customer" or not identity.get("tenant_id"):
        raise HTTPException(status_code=403, detail="customer_account_required")
    return identity





def operator_identity(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "operator":
        raise HTTPException(status_code=403, detail="operator_account_required")
    return identity


def database_is_ready() -> bool:
    """Return whether PostgreSQL accepts a simple query."""
    try:
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
            connect_timeout=2,
        ) as connection:
            connection.execute("SELECT 1")
    except (psycopg.Error, ValueError):
        return False
    return True


@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    """Process liveness; intentionally independent of external dependencies."""
    return {"status": "ok", "service": "picho-control-plane"}


@app.get("/health/ready", tags=["health"])
def readiness() -> dict[str, str]:
    """Readiness requires a successful PostgreSQL connectivity check."""
    if not database_is_ready():
        raise HTTPException(status_code=503, detail="database_unavailable")
    return {"status": "ready", "service": "picho-control-plane"}


@app.get("/api/v1/platform", tags=["platform"])
def platform_info() -> dict[str, object]:
    """Describe the current product boundary without exposing infrastructure secrets."""
    return {
        "product": "Picho Hosting",
        "phase": "PH-10.3.5.1",
        "hosting_modes": ["shared", "dedicated"],
        "customer_provisioning_enabled": False,
        "deployment_intents_enabled": True,
        "cloudflare_integration": "operator_dns_api_additive_only",
        "tls_edge": "caddy_on_demand",
        # Mail components are present in the repository, but PH-MAIL-08
        # production acceptance has not been completed. Keep the runtime gate
        # separate from implementation status so clients cannot mistake code
        # availability for an enabled customer service.
        "mail_hosting": "implemented_not_production_qualified",
        "mail_service_enabled": os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").strip().lower() == "true",
        "mail_components": {
            "postfix": "implemented_unqualified",
            "dovecot": "implemented_unqualified",
            "rspamd": "implemented_unqualified",
            "provisioning_adapter": "implemented_unqualified",
            "webmail": "implemented_unqualified",
        },
        "billing_enabled": False,
        "authentication": "operator_and_customer",
        "authentication_rate_limiting": "enabled",
        "customer_email_verification": "required_before_customer_session",
        "support_ticketing_enabled": True,
        "support_email_operations_dashboard_enabled": True,
        "support_sla_dashboard_enabled": True,
        "support_sla_lifecycle_integration_enabled": True,
        "live_support_chat_enabled": True,
        "mfa": "available_per_identity",
        "customer_workspaces_enabled": True,
        "release_archive_registry_enabled": True,
        "domain_ownership_verification_enabled": True,
        "static_website_publication_enabled": True,
        "dynamic_workload_execution_enabled": False,
    }


def _issue_login_response(
    identity: dict, secret: str, user_agent: str | None = None
) -> dict[str, object]:
    """Require a second factor before creating a persistent session when MFA is enabled."""
    if mfa_is_enabled(identity):
        challenge = issue_access_token(
            identity["sub"], identity["role"], secret,
            tenant_id=identity.get("tenant_id"),
            ttl_seconds=300,
            purpose="mfa_challenge",
        )
        challenge_identity = verify_access_token(challenge, secret)
        register_mfa_challenge(identity, challenge_identity["sid"], ttl_seconds=300)
        return {
            "mfa_required": True,
            "challenge_token": challenge,
            "expires_in": 300,
        }
    session_id = create_session(identity, TOKEN_TTL_SECONDS, user_agent=user_agent)
    token = issue_access_token(
        identity["sub"], identity["role"], secret,
        tenant_id=identity.get("tenant_id"), session_id=session_id,
    )
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_TTL_SECONDS}


def _verify_mfa_reauthentication(identity: dict, password: str) -> None:
    if identity.get("role") == "operator":
        authenticate_bootstrap_user(identity["sub"], password)
        return
    customer = authenticate_customer(identity["sub"], password)
    if customer is None:
        raise HTTPException(status_code=401, detail="invalid_credentials")
    if customer.get("account_status") != "active":
        raise HTTPException(status_code=403, detail="customer_account_inactive")


@app.post("/api/v1/auth/token", tags=["authentication"])
def create_token(request: TokenRequest, http_request: Request, response: Response) -> dict[str, object]:
    """Exchange the configured bootstrap operator credentials for a short-lived token."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    enforce_login_rate_limit(http_request, request.email)
    identity = authenticate_bootstrap_user(request.email, request.password)
    _, _, secret = auth_config()
    return _issue_login_response(identity, secret, http_request.headers.get("user-agent"))


@app.post("/api/v1/auth/login", tags=["authentication"])
def unified_login(request: TokenRequest, http_request: Request, response: Response) -> dict[str, object]:
    """Authenticate either an operator or customer and return the resolved role."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    enforce_login_rate_limit(http_request, request.email)
    _, _, secret = auth_config()

    # Resolve identity from credentials, never from a user-selected portal.
    try:
        identity = authenticate_bootstrap_user(request.email, request.password)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        customer = authenticate_customer(request.email, request.password)
        if customer is None:
            raise HTTPException(status_code=401, detail="invalid_credentials",
                                headers={"WWW-Authenticate": "Bearer"})
        if customer.get("account_status") != "active":
            raise HTTPException(status_code=403, detail="customer_account_inactive")
        identity = {"sub": customer["sub"], "role": "customer",
                    "tenant_id": customer["tenant_id"]}

    result = _issue_login_response(identity, secret, http_request.headers.get("user-agent"))
    result["role"] = identity["role"]
    return result


@app.post("/api/v1/auth/mfa/challenge", tags=["authentication"])
def complete_mfa_login(
    request: MfaChallengeRequest, http_request: Request, response: Response
) -> dict[str, object]:
    """Complete a short-lived password-authenticated challenge with TOTP or recovery code."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    _, _, secret = auth_config()
    challenge = verify_access_token(request.challenge_token, secret)
    if challenge.get("purpose") != "mfa_challenge":
        raise HTTPException(status_code=401, detail="mfa_challenge_invalid")
    identity = {
        "sub": challenge["sub"],
        "role": challenge["role"],
        "tenant_id": challenge.get("tenant_id"),
    }
    enforce_mfa_challenge_rate_limit(http_request, identity["sub"])
    if not mfa_is_enabled(identity) or not verify_mfa_factor(
        identity, request.code, challenge_id=challenge["sid"]
    ):
        raise HTTPException(status_code=401, detail="mfa_code_invalid")
    session_id = create_session(
        identity, TOKEN_TTL_SECONDS, user_agent=http_request.headers.get("user-agent")
    )
    token = issue_access_token(
        identity["sub"], identity["role"], secret,
        tenant_id=identity.get("tenant_id"), session_id=session_id,
    )
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_TTL_SECONDS}


@app.get("/api/v1/auth/mfa/status", tags=["authentication"])
def read_mfa_status(response: Response, identity: dict = Depends(current_identity)) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return mfa_status(identity)


@app.post("/api/v1/auth/mfa/enroll", tags=["authentication"])
def start_mfa_enrollment(
    request: MfaEnrollmentRequest, http_request: Request, response: Response,
    identity: dict = Depends(current_identity)
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    enforce_mfa_challenge_rate_limit(http_request, identity["sub"])
    _verify_mfa_reauthentication(identity, request.current_password)
    return begin_mfa_enrollment(identity)


@app.post("/api/v1/auth/mfa/confirm", tags=["authentication"])
def finish_mfa_enrollment(
    request: MfaCodeRequest, http_request: Request, response: Response,
    identity: dict = Depends(current_identity)
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    enforce_mfa_challenge_rate_limit(http_request, identity["sub"])
    recovery_codes = confirm_mfa_enrollment(identity, request.code)
    if recovery_codes is None:
        raise HTTPException(status_code=400, detail="mfa_code_invalid_or_enrollment_missing")
    return {
        "status": "enabled",
        "recovery_codes": recovery_codes,
        "message": "MFA enabled. Save these recovery codes; all existing sessions have been signed out.",
    }


@app.post("/api/v1/auth/mfa/disable", tags=["authentication"])
def disable_multi_factor_authentication(
    request: MfaDisableRequest, http_request: Request, response: Response,
    identity: dict = Depends(current_identity)
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    enforce_mfa_challenge_rate_limit(http_request, identity["sub"])
    _verify_mfa_reauthentication(identity, request.current_password)
    if not verify_mfa_factor(identity, request.code):
        raise HTTPException(status_code=401, detail="mfa_code_invalid")
    if not disable_mfa(identity):
        raise HTTPException(status_code=409, detail="mfa_not_enabled")
    return {"status": "disabled", "message": "MFA disabled. All sessions have been signed out."}


@app.post("/api/v1/auth/logout", tags=["authentication"])
def logout_current_session(identity: dict = Depends(current_identity)) -> dict[str, str]:
    """Revoke the authenticated bearer session immediately."""
    session_id = identity.get("sid")
    if not isinstance(session_id, str) or not revoke_session(session_id, identity):
        raise HTTPException(status_code=401, detail="session_invalid_or_revoked")
    return {"status": "logged_out"}


@app.get("/api/v1/auth/sessions", tags=["authentication"])
def read_auth_sessions(
    response: Response, identity: dict = Depends(current_identity)
) -> dict[str, object]:
    """List active sessions for the authenticated identity and current workspace."""
    response.headers["Cache-Control"] = "no-store"
    return {"sessions": list_sessions(identity, identity.get("sid"))}


@app.delete("/api/v1/auth/sessions/{session_id}", tags=["authentication"])
def revoke_one_session(session_id: UUID, identity: dict = Depends(current_identity)) -> dict[str, str]:
    """Revoke another active session belonging to this exact identity."""
    if not revoke_session(str(session_id), identity, reason="session_revoked"):
        raise HTTPException(status_code=404, detail="session_not_found")
    return {"status": "session_revoked"}


@app.post("/api/v1/auth/logout-all", tags=["authentication"])
def logout_all_sessions(identity: dict = Depends(current_identity)) -> dict[str, object]:
    """Revoke all active sessions for the authenticated identity."""
    count = revoke_all_sessions(identity)
    return {"status": "logged_out", "revoked_sessions": count}


@app.get("/api/v1/auth/me", tags=["authentication"])
def read_current_identity(identity: dict = Depends(current_identity)) -> dict[str, str]:
    """Return the authenticated operator identity."""
    result = {"email": identity["sub"], "role": identity["role"]}
    if identity.get("tenant_id"):
        result["tenant_id"] = identity["tenant_id"]
    return result











@app.get("/api/v1/customer/workspace", tags=["customer workspace"])
def customer_workspace(identity: dict = Depends(customer_identity)) -> dict[str, object]:
    workspace = get_workspace(identity["tenant_id"])
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace_not_found")
    return workspace

@app.post("/api/v1/customer/domains", status_code=201, tags=["customer domains"])
def customer_add_domain(request: DomainRequest, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        return create_domain(identity["tenant_id"], request.site_id, request.hostname)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="site_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="domain_already_registered") from exc


@app.get("/api/v1/customer/domains", tags=["customer domains"])
def customer_list_domains(identity: dict = Depends(customer_identity)) -> list[dict[str, object]]:
    return list_domains(identity["tenant_id"])


@app.post("/api/v1/customer/domains/{domain_id}/verify", tags=["customer domains"])
def customer_verify_domain(domain_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = verify_domain(identity["tenant_id"], domain_id)
    if result is None:
        raise HTTPException(status_code=404, detail="domain_not_found")
    return result


@app.post("/api/v1/customer/domains/{domain_id}/regenerate-token", tags=["customer domains"])
def customer_regenerate_domain_token(domain_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = regenerate_domain_token(identity["tenant_id"], domain_id, identity["sub"])
    if result is None:
        raise HTTPException(status_code=404, detail="pending_domain_not_found")
    return result


@app.delete("/api/v1/customer/domains/{domain_id}", tags=["customer domains"])
def customer_delete_domain(domain_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    if not delete_pending_domain(identity["tenant_id"], domain_id, identity["sub"]):
        raise HTTPException(status_code=409, detail="domain_not_found_or_already_verified")
    return {"deleted": True, "domain_id": str(domain_id)}

@app.patch("/api/v1/customer/domains/{domain_id}", tags=["customer domains"])
def customer_reassign_domain(domain_id: UUID, request: DomainUpdateRequest,
                             identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        result = reassign_customer_domain(identity["tenant_id"], domain_id, request.site_id, identity["sub"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="site_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="domain_not_found")
    return result


@app.post("/api/v1/customer/domains/{domain_id}/disable", tags=["customer domains"])
def customer_disable_domain(domain_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = disable_customer_domain(identity["tenant_id"], domain_id, identity["sub"])
    if result is None:
        raise HTTPException(status_code=409, detail="verified_domain_not_found_or_already_disabled")
    return result


@app.delete("/api/v1/customer/domains/{domain_id}/disabled", tags=["customer domains"])
def customer_delete_disabled_domain(domain_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    if not delete_disabled_domain(identity["tenant_id"], domain_id, identity["sub"]):
        raise HTTPException(status_code=409, detail="domain_must_be_disabled_before_deletion")
    return {"deleted": True, "domain_id": str(domain_id)}


@app.delete("/api/v1/admin/domains/{domain_id}", tags=["admin"])
def operator_delete_domain(domain_id: UUID, force: bool = Query(default=False), identity: dict = Depends(operator_identity)) -> dict[str, object]:
    if not admin_delete_domain(domain_id, actor=identity["sub"], force=force):
        raise HTTPException(status_code=404, detail="domain_not_found_or_force_required")
    return {"deleted": True, "domain_id": str(domain_id)}

@app.post("/api/v1/customer/sites/{site_id}/releases", status_code=201, tags=["customer releases"])
async def customer_upload_release(
    site_id: UUID,
    file: UploadFile = File(...),
    identity: dict = Depends(customer_identity),
) -> dict[str, object]:
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=422, detail="zip_archive_required")
    chunks = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="archive_too_large")
        chunks.append(chunk)
    try:
        release = store_release(identity["tenant_id"], site_id, file.filename, b"".join(chunks))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="site_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        await file.close()
    return release


@app.get("/api/v1/customer/sites/{site_id}/releases", tags=["customer releases"])
def customer_list_releases(site_id: UUID, identity: dict = Depends(customer_identity)) -> list[dict[str, object]]:
    return list_releases(identity["tenant_id"], site_id)


@app.post("/api/v1/customer/sites/{site_id}/releases/{release_id}/select", tags=["customer releases"])
def customer_select_release(
    site_id: UUID, release_id: UUID, identity: dict = Depends(customer_identity)
) -> dict[str, object]:
    release = select_release(identity["tenant_id"], site_id, release_id)
    if release is None:
        raise HTTPException(status_code=404, detail="release_not_found")
    return release





@app.get("/api/v1/customer/sites/{site_id}/publications", tags=["customer publishing"])
def customer_publications(site_id: UUID, identity: dict = Depends(customer_identity)) -> list[dict[str, object]]:
    return publication_status(identity["tenant_id"], site_id)


@app.post("/api/v1/customer/sites/{site_id}/releases/{release_id}/publish", tags=["customer publishing"])
def customer_publish_release(
    site_id: UUID, release_id: UUID, identity: dict = Depends(customer_identity)
) -> dict[str, object]:
    result = enqueue_publication(identity["tenant_id"], site_id, release_id)
    if result is None:
        raise HTTPException(status_code=404, detail="release_not_found")
    return result


@app.post("/api/v1/customer/sites/{site_id}/releases/{release_id}/rollback", tags=["customer publishing"])
def customer_rollback_release(
    site_id: UUID, release_id: UUID, identity: dict = Depends(customer_identity)
) -> dict[str, object]:
    try:
        result = rollback_release(identity["tenant_id"], site_id, release_id, identity["sub"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="release_not_found")
    return result

@app.get("/api/v1/admin/domains", tags=["admin"])
def admin_domains(identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_all_domains()

@app.get("/api/v1/admin/summary", tags=["admin"])
def admin_summary(identity: dict = Depends(operator_identity)) -> dict[str, int]:
    customers = list_customers()
    tenants = list_tenants()
    sites = list_all_sites()
    deployments = count_all_deployments()
    return {"customers": len(customers), "tenants": len(tenants), "sites": len(sites),
            "deployments": deployments}


@app.post("/api/v1/admin/customers", status_code=201, tags=["admin"])
def admin_create_customer(request: CustomerRegistration, identity: dict = Depends(operator_identity)) -> dict[str, object]:
    """Create an immediately active customer workspace without email delivery."""
    try:
        customer = create_customer(
            request.email, request.password, request.workspace_name, request.workspace_slug, request.hosting_plan_slug
        )
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="email_or_workspace_slug_already_exists") from exc
    return {"status": "active", "message": "Customer workspace created and activated. Share the temporary password securely.",
            "customer": {k: customer[k] for k in ("email", "tenant_id", "tenant_name", "tenant_slug", "role")}}


@app.get("/api/v1/admin/customers", tags=["admin"])
def admin_customers(identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_customers()


@app.patch("/api/v1/admin/customers/{customer_id}/status", tags=["admin"])
def admin_update_customer_status(
    customer_id: UUID,
    request: CustomerAccountStatusRequest,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    """Suspend, reactivate or permanently close a customer account."""
    try:
        result = set_customer_account_status(
            str(customer_id), request.status, identity["sub"], request.reason.strip()
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_customer_account_status") from exc
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail="customer_not_found")
    if result["status"] == "invalid_transition":
        raise HTTPException(status_code=409, detail="customer_account_transition_not_allowed")
    return result


@app.get("/api/v1/admin/tenants", tags=["admin"])
def admin_tenants(identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_tenants()


@app.get("/api/v1/admin/sites", tags=["admin"])
def admin_sites(identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_all_sites()


@app.get("/api/v1/admin/deployments", tags=["admin"])
def admin_deployments(limit: int = Query(default=100, ge=1, le=500),
                      identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_all_deployments(limit)

@app.post("/api/v1/customers/register", status_code=403, tags=["customers"])
def register_customer() -> dict[str, str]:
    """Public self-registration is disabled; operators provision customer workspaces."""
    raise HTTPException(status_code=403, detail="customer_self_registration_disabled")


@app.get("/api/v1/customers/verify-email", response_class=HTMLResponse, tags=["customers"])
def verification_confirmation_page() -> str:
    """Show a confirmation form; link scanners cannot consume or transmit the token."""
    return ("<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Verify Picho email</title></head><body style='font-family:system-ui;max-width:34rem;margin:4rem auto;padding:1rem'>"
            "<h1>Verify your Picho email</h1><p>Confirm to activate your customer account.</p>"
            "<form method='post' action='/api/v1/customers/verify-email'>"
            "<input id='verification-token' type='hidden' name='token' value=''>"
            "<button id='verify-button' type='submit' disabled>Verify email address</button></form>"
            "<p id='verification-error' role='alert'></p>"
            "<script>const token=new URLSearchParams(location.hash.slice(1)).get('token');"
            "if(token){document.getElementById('verification-token').value=token;"
            "document.getElementById('verify-button').disabled=false;}else{"
            "document.getElementById('verification-error').textContent='Verification token missing. Request a new email.';}"
            "</script></body></html>")


@app.post("/api/v1/customers/verify-email", response_class=HTMLResponse, tags=["customers"])
def verify_email(token: str = Form(..., min_length=20, max_length=256)) -> str:
    if not verify_customer_email_token(token):
        raise HTTPException(status_code=400, detail="verification_link_invalid_or_expired")
    return ("<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Email verified</title></head><body style='font-family:system-ui;max-width:34rem;margin:4rem auto;padding:1rem'>"
            "<h1>Email verified</h1><p>Your Picho account is active. You can now sign in.</p></body></html>")


@app.post("/api/v1/customers/resend-verification", status_code=202, tags=["customers"])
def resend_customer_verification(request: CustomerEmailRequest, http_request: Request) -> dict[str, str]:
    """Resend a verification email without disclosing whether an address is registered."""
    enforce_verification_resend_rate_limit(http_request, request.email)
    pending = create_pending_customer_verification_for_email(request.email)
    if pending is not None:
        recipient, verification_token = pending
        try:
            send_verification_email(recipient, verification_token)
        except (OSError, RuntimeError, smtplib.SMTPException, ValueError) as exc:
            raise HTTPException(status_code=503, detail="verification_email_delivery_unavailable") from exc
    return {"status": "accepted", "message": "If the account needs verification, an email will be sent."}


@app.get("/api/v1/customers/password-reset", response_class=HTMLResponse, tags=["customers"])
def password_reset_page(response: Response) -> str:
    """Serve reset form; the bearer-like token is read only from the URL fragment."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return (
        "<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Reset Picho password</title></head><body style='font-family:system-ui;max-width:34rem;margin:4rem auto;padding:1rem'>"
        "<h1>Reset your Picho password</h1><p>Choose a password with at least 12 characters. This link expires in 30 minutes and can be used once.</p>"
        "<form id='password-reset-form'><input id='password-reset-token' type='hidden'>"
        "<label for='password-reset-password'>New password</label><input id='password-reset-password' type='password' minlength='12' maxlength='256' autocomplete='new-password' required>"
        "<label for='password-reset-confirm'>Confirm new password</label><input id='password-reset-confirm' type='password' minlength='12' maxlength='256' autocomplete='new-password' required>"
        "<button type='submit'>Reset password</button><p id='password-reset-feedback' role='status'></p></form><script>"
        "const token=new URLSearchParams(location.hash.slice(1)).get('token')||'';"
        "document.getElementById('password-reset-token').value=token;"
        "if(!token){document.getElementById('password-reset-feedback').textContent='Reset token missing. Request a new link.';document.getElementById('password-reset-form').hidden=true;}"
        "document.getElementById('password-reset-form').addEventListener('submit',async event=>{event.preventDefault();"
        "const out=document.getElementById('password-reset-feedback');const password=document.getElementById('password-reset-password').value;"
        "if(password!==document.getElementById('password-reset-confirm').value){out.textContent='Passwords do not match.';return;}"
        "out.textContent='Updating password…';try{const response=await fetch('/api/v1/customers/password-reset/complete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token,password})});"
        "const data=await response.json();if(!response.ok)throw new Error(data.detail||'password_reset_failed');"
        "out.textContent='Password updated. All sessions have been signed out. Return to Picho to sign in.';"
        "document.getElementById('password-reset-form').hidden=true;history.replaceState(null,'',location.pathname);"
        "}catch(error){out.textContent=error.message==='password_reset_invalid_or_expired'?'This reset link is invalid or expired. Request a new one.':error.message;}});"
        "</script></body></html>"
    )


def _deliver_password_reset_email_safely(recipient: str, reset_token: str) -> None:
    try:
        send_password_reset_email(recipient, reset_token)
    except (OSError, RuntimeError, smtplib.SMTPException, ValueError):
        # Do not expose delivery state or recipient details to the requesting client.
        logger.warning("Password reset email delivery failed")


@app.post("/api/v1/customers/password-reset/request", status_code=202, tags=["customers"])
def request_customer_password_reset(
    request: CustomerEmailRequest, http_request: Request, background_tasks: BackgroundTasks
) -> dict[str, str]:
    """Return the same response whether or not an eligible customer exists."""
    enforce_password_reset_rate_limit(http_request, request.email)
    pending = create_password_reset_for_email(request.email)
    if pending is not None:
        recipient, reset_token = pending
        # Queue SMTP work after the response so delivery latency cannot reveal account existence.
        background_tasks.add_task(_deliver_password_reset_email_safely, recipient, reset_token)
    return {"status":"accepted",
            "message":"If an eligible account exists, a password reset email will be sent."}


@app.post("/api/v1/customers/password-reset/complete", tags=["customers"])
def complete_customer_password_reset(request: PasswordResetComplete, response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    if not reset_customer_password(request.token, request.password):
        raise HTTPException(status_code=400, detail="password_reset_invalid_or_expired")
    return {"status":"password_updated","message":"Password updated. All sessions have been signed out."}


@app.post("/api/v1/customers/token", tags=["customers"])
def customer_token(request: TokenRequest, http_request: Request, response: Response) -> dict[str, object]:
    """Exchange verified customer credentials for a tenant-scoped access token."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    enforce_login_rate_limit(http_request, request.email)
    _, _, secret = auth_config()
    customer = authenticate_customer(request.email, request.password)
    if customer is None:
        raise HTTPException(status_code=401, detail="invalid_credentials",
                            headers={"WWW-Authenticate": "Bearer"})
    if customer.get("account_status") != "active":
        raise HTTPException(status_code=403, detail="customer_account_inactive")
    session_identity = {"sub": customer["sub"], "role": "customer", "tenant_id": customer["tenant_id"]}
    return _issue_login_response(session_identity, secret, http_request.headers.get("user-agent"))


@app.get("/api/v1/customer/sites", tags=["customer sites"])
def customer_sites(identity: dict = Depends(customer_identity)) -> list[dict[str, object]]:
    return list_sites(identity["tenant_id"])


@app.post("/api/v1/customer/sites", status_code=201, tags=["customer sites"])
def customer_create_site(request: SiteRequest, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        return create_site(identity["tenant_id"], request.name, request.slug, request.plan)
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="site_slug_already_exists") from exc

@app.patch("/api/v1/customer/sites/{site_id}", tags=["customer sites"])
def customer_update_site(site_id: UUID, request: SiteUpdateRequest,
                         identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        result = update_site(identity["tenant_id"], str(site_id), request.name, request.slug, request.plan, identity["sub"])
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="site_slug_already_exists") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="site_not_found")
    return result

@app.delete("/api/v1/customer/sites/{site_id}", tags=["customer sites"])
def customer_delete_site(site_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = delete_empty_site(identity["tenant_id"], str(site_id), identity["sub"])
    if result == "not_found":
        raise HTTPException(status_code=404, detail="site_not_found")
    if result == "has_dependencies":
        raise HTTPException(status_code=409, detail="site_has_domains_releases_or_publication_jobs")
    return {"deleted": True, "site_id": str(site_id)}

@app.post("/api/v1/customer/sites/{site_id}/suspend", tags=["customer sites"])
def customer_suspend_site(site_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = transition_site_status(identity["tenant_id"], str(site_id), "suspended", identity["sub"])
    if result == "not_found":
        raise HTTPException(status_code=404, detail="site_not_found")
    if result != "suspended":
        raise HTTPException(status_code=409, detail="site_not_active")
    return {"site_id": str(site_id), "status": result}


@app.post("/api/v1/customer/sites/{site_id}/reactivate", tags=["customer sites"])
def customer_reactivate_site(site_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    result = transition_site_status(identity["tenant_id"], str(site_id), "active", identity["sub"])
    if result == "not_found":
        raise HTTPException(status_code=404, detail="site_not_found")
    if result != "active":
        raise HTTPException(status_code=409, detail="site_not_suspended_or_no_published_release")
    return {"site_id": str(site_id), "status": result}

@app.post("/api/v1/customer/tickets", status_code=201, tags=["customer support"])
def customer_create_ticket(request: TicketCreateRequest, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        return create_ticket(identity["tenant_id"], identity["sub"], request.subject,
                             request.category, request.priority, request.body)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/customer/tickets", tags=["customer support"])
def customer_tickets(identity: dict = Depends(customer_identity)) -> list[dict[str, object]]:
    return list_customer_tickets(identity["tenant_id"])


@app.get("/api/v1/customer/tickets/{ticket_id}", tags=["customer support"])
def customer_ticket_detail(ticket_id: UUID, identity: dict = Depends(customer_identity)) -> dict[str, object]:
    ticket = get_ticket(ticket_id, tenant_id=identity["tenant_id"], include_internal=False)
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket_not_found")
    return ticket


@app.post("/api/v1/customer/tickets/{ticket_id}/replies", status_code=201, tags=["customer support"])
def customer_ticket_reply(ticket_id: UUID, request: TicketReplyRequest,
                          identity: dict = Depends(customer_identity)) -> dict[str, object]:
    try:
        reply = add_ticket_reply(ticket_id, identity["tenant_id"], identity["sub"],
                                 "customer", request.body, internal_note=False)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if reply is None:
        raise HTTPException(status_code=404, detail="ticket_not_found")
    return reply


@app.get("/api/v1/admin/tickets", tags=["admin support"])
def admin_tickets(status: str | None = Query(default=None, pattern=r"^(open|in_progress|waiting_customer|resolved|closed)$"),
                  limit: int = Query(default=100, ge=1, le=200),
                  identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_admin_tickets(status=status, limit=limit)


@app.get("/api/v1/admin/tickets/{ticket_id}", tags=["admin support"])
def admin_ticket_detail(ticket_id: UUID, identity: dict = Depends(operator_identity)) -> dict[str, object]:
    ticket = get_ticket(ticket_id, include_internal=True)
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket_not_found")
    return ticket


@app.patch("/api/v1/admin/tickets/{ticket_id}", tags=["admin support"])
def admin_update_ticket(ticket_id: UUID, request: TicketUpdateRequest,
                        identity: dict = Depends(operator_identity)) -> dict[str, object]:
    fields = request.model_fields_set
    try:
        ticket = update_ticket(ticket_id, status=request.status, priority=request.priority,
                               assigned_to=request.assigned_to, set_assigned_to="assigned_to" in fields,
                               actor_role="operator", actor_identifier=identity["sub"])
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket_not_found")
    return ticket


@app.post("/api/v1/admin/tickets/{ticket_id}/replies", status_code=201, tags=["admin support"])
def admin_ticket_reply(ticket_id: UUID, request: AdminTicketReplyRequest,
                       identity: dict = Depends(operator_identity)) -> dict[str, object]:
    try:
        reply = add_ticket_reply(ticket_id, None, identity["sub"], "operator",
                                 request.body, internal_note=request.internal_note)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if reply is None:
        raise HTTPException(status_code=404, detail="ticket_not_found")
    return reply


@app.post("/api/v1/customer/live-chat/session", status_code=201, tags=["customer live chat"])
def customer_start_live_chat(identity: dict = Depends(customer_identity)) -> dict[str, object]:
    conversation = create_or_get_customer_conversation(identity["tenant_id"], identity["sub"])
    if conversation["status"] == "closed":
        raise HTTPException(status_code=409, detail="live_chat_conversation_closed")
    token = issue_live_chat_socket_ticket(
        UUID(conversation["id"]), identity["sub"], "customer", identity["tenant_id"])
    if token is None:
        raise HTTPException(status_code=404, detail="live_chat_conversation_not_found")
    detail = get_live_chat_conversation(UUID(conversation["id"]), tenant_id=identity["tenant_id"])
    messages = detail.get("messages", []) if detail else []
    last_sequence = max((int(item["sequence_id"]) for item in messages), default=0)
    return {"conversation": detail, "socket_token": token,
            "socket_expires_in": 90, "last_sequence": last_sequence}


@app.get("/api/v1/admin/live-chat/conversations", tags=["admin live chat"])
def admin_live_chat_conversations(
    status: str | None = Query(default=None, pattern=r"^(open|active|waiting_customer|closed)$"),
    limit: int = Query(default=100, ge=1, le=200),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    return list_live_chat_conversations(status=status, limit=limit)


@app.post("/api/v1/admin/live-chat/conversations/{conversation_id}/connect", tags=["admin live chat"])
def admin_connect_live_chat(
    conversation_id: UUID, identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    conversation = get_live_chat_conversation(conversation_id, include_messages=True)
    if conversation is None:
        raise HTTPException(status_code=404, detail="live_chat_conversation_not_found")
    if conversation["status"] == "closed":
        raise HTTPException(status_code=409, detail="live_chat_conversation_closed")
    conversation = update_live_chat_conversation(conversation_id, status="active", assigned_to=identity["sub"], set_assigned_to=True)
    token = issue_live_chat_socket_ticket(conversation_id, identity["sub"], "operator")
    detail = get_live_chat_conversation(conversation_id, include_messages=True)
    messages = detail.get("messages", []) if detail else []
    last_sequence = max((int(item["sequence_id"]) for item in messages), default=0)
    return {"conversation": detail, "socket_token": token,
            "socket_expires_in": 90, "last_sequence": last_sequence}


@app.patch("/api/v1/admin/live-chat/conversations/{conversation_id}", tags=["admin live chat"])
def admin_update_live_chat(
    conversation_id: UUID, request: LiveChatUpdateRequest,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    if not request.model_fields_set:
        raise HTTPException(status_code=422, detail="no_live_chat_updates")
    conversation = update_live_chat_conversation(
        conversation_id, status=request.status, assigned_to=request.assigned_to,
        set_assigned_to="assigned_to" in request.model_fields_set)
    if conversation is None:
        raise HTTPException(status_code=404, detail="live_chat_conversation_not_found")
    return conversation


@app.websocket("/api/v1/live-chat/ws")
async def live_chat_websocket(websocket: WebSocket, token: str = Query(...),
                              after: int = Query(default=0, ge=0)) -> None:
    ticket = await asyncio.to_thread(consume_live_chat_socket_ticket, token)
    if ticket is None:
        await websocket.close(code=4401)
        return
    conversation_id = UUID(ticket["conversation_id"])
    tenant_id = ticket["tenant_id"] if ticket["principal_role"] == "customer" else None
    conversation = await asyncio.to_thread(
        get_live_chat_conversation, conversation_id, tenant_id, False)
    if conversation is None:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    await websocket.send_json({"type": "connected", "conversation_id": str(conversation_id),
                               "status": conversation["status"]})
    cursor = after
    last_poll = 0.0
    last_message_at = 0.0
    last_status = conversation["status"]
    try:
        while True:
            payload = None
            try:
                payload = await asyncio.wait_for(websocket.receive_json(), timeout=0.25)
            except asyncio.TimeoutError:
                pass
            except ValueError:
                await websocket.send_json({"type": "error", "detail": "invalid_message_payload"})
            if isinstance(payload, dict):
                kind = payload.get("type")
                if kind == "ping":
                    await websocket.send_json({"type": "pong"})
                elif kind == "message":
                    body = payload.get("body")
                    now = time.monotonic()
                    if not isinstance(body, str) or not body.strip() or len(body) > 4000:
                        await websocket.send_json({"type": "error", "detail": "live_chat_message_length_invalid"})
                    elif now - last_message_at < 0.5:
                        await websocket.send_json({"type": "error", "detail": "live_chat_rate_limited"})
                    else:
                        try:
                            await asyncio.to_thread(
                                add_live_chat_message, conversation_id,
                                ticket["principal_email"], ticket["principal_role"],
                                body, tenant_id)
                            last_message_at = now
                            await websocket.send_json({"type": "accepted"})
                        except ValueError as exc:
                            await websocket.send_json({"type": "error", "detail": str(exc)})
                else:
                    await websocket.send_json({"type": "error", "detail": "unsupported_live_chat_event"})
            if time.monotonic() - last_poll >= 0.75:
                messages = await asyncio.to_thread(
                    list_live_chat_messages_after, conversation_id, cursor)
                for message in messages:
                    await websocket.send_json({"type": "message", "message": message})
                    cursor = int(message["sequence_id"])
                current = await asyncio.to_thread(
                    get_live_chat_conversation, conversation_id, tenant_id, False)
                if current is None:
                    await websocket.close(code=4404)
                    return
                if current["status"] != last_status:
                    last_status = current["status"]
                    await websocket.send_json({"type": "status", "status": last_status})
                if last_status == "closed":
                    await websocket.close(code=4409)
                    return
                last_poll = time.monotonic()
    except WebSocketDisconnect:
        return


@app.get("/api/v1/admin/support/sla/summary", tags=["admin support"])
def admin_support_sla_summary(
    approaching_minutes: int = Query(default=60, ge=1, le=1440),
    identity: dict = Depends(operator_identity),
) -> dict[str, int | float]:
    return sla_dashboard_summary(approaching_minutes=approaching_minutes)


@app.get("/api/v1/admin/support/sla/tickets", tags=["admin support"])
def admin_support_sla_tickets(
    bucket: str = Query(default="all", pattern=r"^(all|breached|approaching|on_track|completed|paused)$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
    approaching_minutes: int = Query(default=60, ge=1, le=1440),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    return list_sla_tickets(
        bucket=bucket, limit=limit, offset=offset,
        approaching_minutes=approaching_minutes,
    )


@app.get("/api/v1/admin/support/sla/tickets/{ticket_id}/audit", tags=["admin support"])
def admin_support_sla_ticket_audit(
    ticket_id: UUID,
    limit: int = Query(default=100, ge=1, le=200),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    events = sla_ticket_audit(ticket_id, limit=limit)
    if events is None:
        raise HTTPException(status_code=404, detail="ticket_sla_not_found")
    return events


@app.get("/api/v1/admin/support/sla/rules", tags=["admin support"])
def admin_support_sla_rules(identity: dict = Depends(operator_identity)) -> list[dict[str, object]]:
    return list_sla_rules()


@app.post("/api/v1/admin/support/sla/rules", status_code=201, tags=["admin support"])
def admin_create_support_sla_rule(
    request: SupportSlaRuleRequest,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    try:
        return save_sla_rule(**request.model_dump(), actor_identifier=identity["sub"])
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="sla_rule_already_exists") from exc


@app.patch("/api/v1/admin/support/sla/rules/{rule_id}", tags=["admin support"])
def admin_update_support_sla_rule(
    rule_id: UUID,
    request: SupportSlaRuleRequest,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    try:
        rule = save_sla_rule(**request.model_dump(), actor_identifier=identity["sub"], rule_id=rule_id)
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="sla_rule_already_exists") from exc
    if rule is None:
        raise HTTPException(status_code=404, detail="sla_rule_not_found")
    return rule


@app.get("/api/v1/admin/support/sla/rules/audit", tags=["admin support"])
def admin_support_sla_rule_audit(
    rule_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=200),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    return list_sla_rule_audit(rule_id=rule_id, limit=limit)


@app.get("/api/v1/admin/support/notifications/summary", tags=["admin support"])
def admin_support_notification_summary(identity: dict = Depends(operator_identity)) -> dict[str, int]:
    return notification_summary()


@app.get("/api/v1/admin/support/notifications", tags=["admin support"])
def admin_support_notifications(
    status: str | None = Query(default=None, pattern=r"^(pending|processing|sent|dead)$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    return list_notifications(status=status, limit=limit, offset=offset)


@app.post("/api/v1/admin/support/notifications/{notification_id}/retry", tags=["admin support"])
def admin_retry_support_notification(
    notification_id: UUID,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    event = retry_dead_notification(notification_id)
    if event is None:
        raise HTTPException(status_code=409, detail="notification_not_dead_or_not_found")
    return event


@app.post("/api/v1/deployments", status_code=202, tags=["deployments"])
def submit_deployment(
    request: DeploymentRequest,
    idempotency_key: str = Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
    identity: dict = Depends(current_identity),
) -> dict[str, object]:
    """Persist a deployment intent. This endpoint never provisions a workload."""
    try:
        record, created = create_deployment(identity.get("tenant_id", identity["sub"]), idempotency_key, request)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "deployment_id": str(record["id"]),
        "status": record.get("status", "queued"),
        "provisioning_enabled": False,
        "created": created,
        "message": (
            "Deployment intent recorded; workload execution is not enabled."
            if created
            else "Matching deployment intent already exists."
        ),
    }


@app.get("/api/v1/deployments", tags=["deployments"])
def read_deployments(
    limit: int = Query(default=50, ge=1, le=100),
    identity: dict = Depends(current_identity),
) -> list[dict[str, object]]:
    """List only deployments owned by the authenticated principal."""
    return list_deployments(identity.get("tenant_id", identity["sub"]), limit)


@app.get("/api/v1/deployments/{deployment_id}", tags=["deployments"])
def read_deployment(
    deployment_id: UUID,
    identity: dict = Depends(current_identity),
) -> dict[str, object]:
    """Read one deployment only when it belongs to the authenticated principal."""
    record = get_deployment(identity.get("tenant_id", identity["sub"]), deployment_id)
    if record is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return record



@app.patch("/api/v1/deployments/{deployment_id}", tags=["deployments"])
def edit_deployment(deployment_id: UUID, request: DeploymentRequest, identity: dict = Depends(current_identity)) -> dict[str, object]:
    tenant_id = identity.get("tenant_id", identity["sub"])
    try:
        record = update_deployment(tenant_id, deployment_id, request, identity["sub"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return {**record, "provisioning_enabled": False}


@app.post("/api/v1/deployments/{deployment_id}/cancel", tags=["deployments"])
def stop_deployment_intent(deployment_id: UUID, identity: dict = Depends(current_identity)) -> dict[str, object]:
    tenant_id = identity.get("tenant_id", identity["sub"])
    try:
        record = cancel_deployment(tenant_id, deployment_id, identity["sub"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return {**record, "provisioning_enabled": False}


@app.post("/api/v1/deployments/{deployment_id}/retry", tags=["deployments"])
def retry_deployment_intent(deployment_id: UUID, identity: dict = Depends(current_identity)) -> dict[str, object]:
    tenant_id = identity.get("tenant_id", identity["sub"])
    try:
        record = retry_deployment(tenant_id, deployment_id, identity["sub"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return {**record, "provisioning_enabled": False}


@app.get("/api/v1/deployments/{deployment_id}/events", tags=["deployments"])
def read_deployment_events(deployment_id: UUID, identity: dict = Depends(current_identity)) -> list[dict[str, object]]:
    tenant_id = identity.get("tenant_id", identity["sub"])
    events = list_deployment_events(tenant_id, deployment_id)
    if events is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return events


@app.get("/api/v1/admin/dns/cloudflare/status", tags=["admin dns"])
def cloudflare_dns_status(identity: dict = Depends(operator_identity)) -> dict[str, object]:
    try:
        return cloudflare_dns.zone_status()
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/admin/dns/cloudflare/records", tags=["admin dns"])
def cloudflare_dns_records(
    name: str | None = Query(default=None, min_length=1, max_length=253),
    identity: dict = Depends(operator_identity),
) -> list[dict[str, object]]:
    try:
        zone = cloudflare_dns.zone_status()
        if name and name.rstrip(".").lower() != zone["name"] and not name.rstrip(".").lower().endswith("." + zone["name"]):
            raise HTTPException(status_code=400, detail="dns_name_outside_configured_zone")
        return cloudflare_dns.list_records(name)
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/admin/dns/cloudflare/records", tags=["admin dns"])
def cloudflare_create_dns_record(
    request: CloudflareDnsRecordRequest,
    identity: dict = Depends(operator_identity),
) -> dict[str, object]:
    try:
        zone = cloudflare_dns.zone_status()
        name = request.name.rstrip(".").lower()
        if name != zone["name"] and not name.endswith("." + zone["name"]):
            raise HTTPException(status_code=400, detail="dns_name_outside_configured_zone")
        record = request.model_dump(exclude_none=True)
        record["name"] = name
        return cloudflare_dns.create_record(record)
    except cloudflare_dns.CloudflareError as exc:
        detail = str(exc)
        status = 409 if "conflict" in detail else 503
        raise HTTPException(status_code=status, detail=detail) from exc


app.include_router(domain_connections_router)
app.include_router(domain_dns_router)
app.include_router(domain_activation_router)
app.include_router(customer_domain_dns_router)
app.include_router(domain_dns_recovery_router)
app.include_router(dns_diagnostics_router)
app.include_router(brevo_domains_router)
app.include_router(mail_router)
app.include_router(mail_dns_router)

app.mount("/panel", StaticFiles(directory=Path(__file__).resolve().parent.parent / "console", html=True), name="picho-panel")
app.mount("/", StaticFiles(directory=Path(__file__).resolve().parent.parent / "console", html=True), name="picho-console")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
