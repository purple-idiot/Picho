"""Picho Hosting control-plane API.

Authentication is enabled; customer provisioning and workload execution remain disabled.
"""
import os
from typing import Any
from uuid import UUID

import psycopg
import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field

from app.security import create_access_token, decode_access_token, verify_password

app = FastAPI(
    title="Picho Hosting Control Plane",
    version="0.3.0",
    description="Picho Admin and customer-panel API foundation. Provisioning is not enabled.",
)
_bearer = HTTPBearer(auto_error=False)


def database_is_ready() -> bool:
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


def get_user_by_email(email: str) -> tuple[Any, ...] | None:
    with psycopg.connect() as connection:
        return connection.execute(
            """SELECT id, password_hash, is_active, is_platform_admin
               FROM picho.users WHERE email = %s""",
            (email,),
        ).fetchone()


def get_user_by_id(user_id: str) -> tuple[Any, ...] | None:
    with psycopg.connect() as connection:
        return connection.execute(
            """SELECT id, email, display_name, is_active, is_platform_admin
               FROM picho.users WHERE id = %s""",
            (user_id,),
        ).fetchone()


def get_user_roles(user_id: str) -> list[str]:
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT role::text FROM picho.customer_memberships
               WHERE user_id = %s ORDER BY role::text""",
            (user_id,),
        ).fetchall()
    return [row[0] for row in rows]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 900


def unauthenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="invalid_credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict[str, Any]:
    if credentials is None:
        raise unauthenticated()
    try:
        claims = decode_access_token(credentials.credentials)
        user = get_user_by_id(claims["sub"])
    except (jwt.InvalidTokenError, RuntimeError, ValueError, KeyError):
        raise unauthenticated() from None
    if user is None or not user[3]:
        raise unauthenticated()
    return {
        "id": str(user[0]),
        "email": user[1],
        "display_name": user[2],
        "is_platform_admin": bool(user[4]),
    }


def require_platform_admin(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if not user["is_platform_admin"]:
        raise HTTPException(status_code=403, detail="platform_admin_required")
    return user


def customer_membership(
    customer_id: UUID, user: dict[str, Any]
) -> tuple[str, str]:
    with psycopg.connect() as connection:
        row = connection.execute(
            """SELECT m.role::text, c.name
               FROM picho.customer_memberships AS m
               JOIN picho.customers AS c ON c.id = m.customer_id
               WHERE m.customer_id = %s AND m.user_id = %s AND c.status = 'active'""",
            (customer_id, user["id"]),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="customer_membership_required")
    return row[0], row[1]


@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok", "service": "picho-control-plane"}


@app.get("/health/ready", tags=["health"])
def readiness() -> dict[str, str]:
    if not database_is_ready():
        raise HTTPException(status_code=503, detail="database_unavailable")
    return {"status": "ready", "service": "picho-control-plane"}


@app.get("/api/v1/platform", tags=["platform"])
def platform_info() -> dict[str, object]:
    return {
        "product": "Picho Hosting",
        "phase": "PH-02",
        "hosting_modes": ["shared", "dedicated"],
        "customer_provisioning_enabled": False,
        "authentication_routes_enabled": True,
        "cloudflare_integration": "planned",
        "mail_hosting": "planned",
    }


@app.post("/api/v1/auth/login", response_model=TokenResponse, tags=["authentication"])
def login(payload: LoginRequest) -> TokenResponse:
    row = get_user_by_email(str(payload.email).lower())
    if row is None or not row[2] or not verify_password(payload.password, row[1]):
        raise unauthenticated()
    user_id = str(row[0])
    if row[3]:
        roles = ["platform_admin"]
    else:
        roles = get_user_roles(user_id)
        if not roles:
            raise unauthenticated()
    token = create_access_token(subject=user_id, roles=roles)
    return TokenResponse(access_token=token)


@app.get("/api/v1/auth/me", tags=["authentication"])
def who_am_i(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return user


@app.get("/api/v1/admin/overview", tags=["platform-admin"])
def admin_overview(
    _user: dict[str, Any] = Depends(require_platform_admin),
) -> dict[str, int]:
    with psycopg.connect() as connection:
        customers = connection.execute(
            "SELECT count(*) FROM picho.customers"
        ).fetchone()[0]
        services = connection.execute(
            "SELECT count(*) FROM picho.hosting_services"
        ).fetchone()[0]
        nodes = connection.execute(
            "SELECT count(*) FROM picho.server_nodes"
        ).fetchone()[0]
        users = connection.execute(
            "SELECT count(*) FROM picho.users"
        ).fetchone()[0]
    return {
        "customers": customers,
        "hosting_services": services,
        "server_nodes": nodes,
        "users": users,
        "provisioning_enabled": 0,
    }


@app.get("/api/v1/customers/{customer_id}/context", tags=["customer"])
def customer_context(
    customer_id: UUID, user: dict[str, Any] = Depends(current_user)
) -> dict[str, str]:
    role, customer_name = customer_membership(customer_id, user)
    return {"customer_id": str(customer_id), "customer_name": customer_name, "role": role}
