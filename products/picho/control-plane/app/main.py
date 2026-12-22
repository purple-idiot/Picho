"""Picho Hosting control-plane API.

Authentication and tenant-scoped project/deployment records are enabled.
Static-site publication is enabled through a separately isolated publisher; arbitrary customer code execution remains disabled.
"""
import hashlib
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import dns.exception
import dns.resolver
import jwt
import psycopg
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field, field_validator

from app.security import create_access_token, decode_access_token, hash_password, verify_password

app = FastAPI(
    title="Picho Hosting Control Plane",
    version="0.4.0",
    description="Picho multi-tenant control plane with isolated static-site publication.",
)
_bearer = HTTPBearer(auto_error=False)
_FQDN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_WRITER_ROLES = {"owner", "admin", "developer"}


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


class SiteCreateRequest(BaseModel):
    hosting_service_id: UUID
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=3, max_length=64)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.fullmatch(value):
            raise ValueError("slug_must_be_lowercase_dns_safe")
        return value


class DomainCreateRequest(BaseModel):
    hosting_service_id: UUID
    fqdn: str = Field(min_length=3, max_length=253)

    @field_validator("fqdn")
    @classmethod
    def normalize_fqdn(cls, value: str) -> str:
        value = value.strip().lower().rstrip(".")
        if not _FQDN_RE.fullmatch(value):
            raise ValueError("fqdn_must_be_a_valid_ascii_domain_name")
        return value


class ArtifactUploadResponse(BaseModel):
    sha256: str
    size_bytes: int
    validation_status: str


class DeploymentCreateRequest(BaseModel):
    site_id: UUID
    domain_id: UUID | None = None
    artifact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifact_size_bytes: int = Field(gt=0, le=10 * 1024 * 1024 * 1024)


class CustomerProvisionRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=3, max_length=64)
    owner_email: EmailStr
    owner_display_name: str = Field(min_length=1, max_length=160)
    owner_password: str | None = Field(default=None, min_length=12, max_length=128)
    hosting_plan_id: UUID

    @field_validator("slug")
    @classmethod
    def validate_customer_slug(cls, value: str) -> str:
        if not _SLUG_RE.fullmatch(value):
            raise ValueError("slug_must_be_lowercase_dns_safe")
        return value

    @field_validator("name", "owner_display_name")
    @classmethod
    def trim_provisioning_names(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name_must_not_be_blank")
        return value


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


def provision_customer_record(payload: CustomerProvisionRequest, actor_user_id: str) -> dict[str, Any]:
    """Create a customer, owner membership and shared static-hosting service atomically."""
    email = str(payload.owner_email).lower()
    password_hash = None
    with psycopg.connect() as connection:
        plan = connection.execute(
            """SELECT id,mode::text,is_active FROM picho.hosting_plans
               WHERE id=%s""",
            (payload.hosting_plan_id,),
        ).fetchone()
        if plan is None or not plan[2]:
            raise HTTPException(status_code=404, detail="active_hosting_plan_not_found")
        if plan[1] != "shared":
            raise HTTPException(status_code=400, detail="private_beta_requires_shared_hosting_plan")

        existing_user = connection.execute(
            """SELECT id,is_active FROM picho.users WHERE email=%s FOR UPDATE""",
            (email,),
        ).fetchone()
        if existing_user is None:
            if payload.owner_password is None:
                raise HTTPException(status_code=422, detail="owner_password_required_for_new_user")
            password_hash = hash_password(payload.owner_password)
        elif not existing_user[1]:
            raise HTTPException(status_code=409, detail="owner_user_account_inactive")

        try:
            customer = connection.execute(
                """INSERT INTO picho.customers(name,slug)
                   VALUES (%s,%s) RETURNING id,name,slug,status,created_at""",
                (payload.name, payload.slug),
            ).fetchone()
            if existing_user is None:
                owner = connection.execute(
                    """INSERT INTO picho.users(email,password_hash,display_name)
                       VALUES (%s,%s,%s) RETURNING id,email,display_name""",
                    (email, password_hash, payload.owner_display_name),
                ).fetchone()
                owner_is_new = True
            else:
                owner = connection.execute(
                    """SELECT id,email,display_name FROM picho.users WHERE id=%s""",
                    (existing_user[0],),
                ).fetchone()
                owner_is_new = False
            connection.execute(
                """INSERT INTO picho.customer_memberships(customer_id,user_id,role)
                   VALUES (%s,%s,'owner')""",
                (customer[0], owner[0]),
            )
            service = connection.execute(
                """INSERT INTO picho.hosting_services
                   (customer_id,plan_id,name,status,isolation)
                   VALUES (%s,%s,'Static Hosting','active','container')
                   RETURNING id,name,status,isolation::text""",
                (customer[0], payload.hosting_plan_id),
            ).fetchone()
            connection.execute(
                """INSERT INTO picho.audit_events
                   (customer_id,actor_user_id,action,resource_type,resource_id,details)
                   VALUES (%s,%s,'customer.provision','customer',%s,
                           jsonb_build_object('owner_email',%s::text,'owner_user_id',%s::text,
                                              'hosting_plan_id',%s::text,'hosting_service_id',%s::text,
                                              'owner_user_created',%s))""",
                (customer[0], actor_user_id, str(customer[0]), email, str(owner[0]),
                 str(payload.hosting_plan_id), str(service[0]), owner_is_new),
            )
        except psycopg.errors.UniqueViolation:
            raise HTTPException(
                status_code=409, detail="customer_slug_or_owner_membership_conflict"
            ) from None

    return {
        "customer": {
            "id": str(customer[0]), "name": customer[1], "slug": customer[2],
            "status": customer[3], "created_at": customer[4],
        },
        "owner": {
            "user_id": str(owner[0]), "email": owner[1],
            "display_name": owner[2], "account_created": owner_is_new,
            "role": "owner",
        },
        "hosting_service": {
            "id": str(service[0]), "name": service[1],
            "status": service[2], "isolation": service[3],
            "hosting_plan_id": str(payload.hosting_plan_id),
        },
        "onboarding": {
            "method": "operator_led",
            "password_delivery": "operator_must_deliver_securely_out_of_band" if owner_is_new
                                 else "existing_account_password_unchanged",
            "customer_console_enabled": False,
        },
    }


def customer_membership(customer_id: UUID, user: dict[str, Any]) -> tuple[str, str]:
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


def require_writer(customer_id: UUID, user: dict[str, Any]) -> tuple[str, str]:
    membership = customer_membership(customer_id, user)
    if membership[0] not in _WRITER_ROLES:
        raise HTTPException(status_code=403, detail="customer_developer_role_required")
    return membership


def create_site_record(customer_id: UUID, user_id: str, payload: SiteCreateRequest) -> dict[str, Any]:
    with psycopg.connect() as connection:
        service = connection.execute(
            """SELECT id FROM picho.hosting_services
               WHERE id=%s AND customer_id=%s AND status='active'""",
            (payload.hosting_service_id, customer_id),
        ).fetchone()
        if service is None:
            raise HTTPException(status_code=404, detail="active_hosting_service_not_found")
        try:
            row = connection.execute(
                """INSERT INTO picho.sites(customer_id,hosting_service_id,name,slug,created_by)
                   VALUES (%s,%s,%s,%s,%s)
                   RETURNING id,customer_id,hosting_service_id,name,slug,status,created_at""",
                (customer_id, payload.hosting_service_id, payload.name.strip(), payload.slug, user_id),
            ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(status_code=409, detail="site_slug_already_exists") from None
        connection.execute(
            """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id)
               VALUES (%s,%s,'site.create','site',%s)""",
            (customer_id, user_id, str(row[0])),
        )
    return {
        "id": str(row[0]), "customer_id": str(row[1]), "hosting_service_id": str(row[2]),
        "name": row[3], "slug": row[4], "status": row[5], "created_at": row[6],
    }


def list_site_records(customer_id: UUID) -> list[dict[str, Any]]:
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT id,customer_id,hosting_service_id,name,slug,status,created_at
               FROM picho.sites WHERE customer_id=%s ORDER BY created_at DESC""",
            (customer_id,),
        ).fetchall()
    return [{
        "id": str(r[0]), "customer_id": str(r[1]), "hosting_service_id": str(r[2]),
        "name": r[3], "slug": r[4], "status": r[5], "created_at": r[6],
    } for r in rows]


def create_domain_record(customer_id: UUID, user_id: str, payload: DomainCreateRequest) -> dict[str, Any]:
    with psycopg.connect() as connection:
        service = connection.execute(
            """SELECT id FROM picho.hosting_services
               WHERE id=%s AND customer_id=%s AND status='active'""",
            (payload.hosting_service_id, customer_id),
        ).fetchone()
        if service is None:
            raise HTTPException(status_code=404, detail="active_hosting_service_not_found")
        try:
            row = connection.execute(
                """INSERT INTO picho.domains(customer_id,hosting_service_id,fqdn)
                   VALUES (%s,%s,%s) RETURNING id,customer_id,hosting_service_id,fqdn,status,created_at""",
                (customer_id, payload.hosting_service_id, payload.fqdn),
            ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(status_code=409, detail="domain_already_registered") from None
        token = secrets.token_urlsafe(32)
        txt_name = f"_picho-verification.{payload.fqdn}"
        expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
        connection.execute(
            """INSERT INTO picho.domain_verification_challenges
               (domain_id,customer_id,txt_name,token_sha256,expires_at)
               VALUES (%s,%s,%s,%s,%s)""",
            (row[0], customer_id, txt_name, hashlib.sha256(token.encode()).hexdigest(), expires_at),
        )
        connection.execute(
            """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id)
               VALUES (%s,%s,'domain.create','domain',%s)""",
            (customer_id, user_id, str(row[0])),
        )
    return {
        "id": str(row[0]), "customer_id": str(row[1]), "hosting_service_id": str(row[2]),
        "fqdn": row[3], "status": row[4], "created_at": row[5],
        "verification": {
            "record_type": "TXT", "name": txt_name, "value": f"picho-verification={token}",
            "expires_at": expires_at,
        },
    }


def list_domain_records(customer_id: UUID) -> list[dict[str, Any]]:
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT id,customer_id,hosting_service_id,fqdn,status,verified_at,created_at
               FROM picho.domains WHERE customer_id=%s ORDER BY created_at DESC""",
            (customer_id,),
        ).fetchall()
    return [{
        "id": str(r[0]), "customer_id": str(r[1]), "hosting_service_id": str(r[2]),
        "fqdn": r[3], "status": r[4], "verified_at": r[5], "created_at": r[6],
    } for r in rows]


def verify_domain_dns(customer_id: UUID, domain_id: UUID, user_id: str) -> dict[str, Any]:
    with psycopg.connect() as connection:
        domain = connection.execute(
            """SELECT id,fqdn,status FROM picho.domains
               WHERE id=%s AND customer_id=%s""",
            (domain_id, customer_id),
        ).fetchone()
        if domain is None:
            raise HTTPException(status_code=404, detail="domain_not_found")
        if domain[2] in ("verified", "active"):
            return {"domain_id": str(domain[0]), "fqdn": domain[1], "status": domain[2]}
        challenges = connection.execute(
            """SELECT id,txt_name,token_sha256 FROM picho.domain_verification_challenges
               WHERE domain_id=%s AND customer_id=%s AND verified_at IS NULL AND expires_at > now()
               ORDER BY created_at DESC""",
            (domain_id, customer_id),
        ).fetchall()
        if not challenges:
            raise HTTPException(status_code=409, detail="domain_verification_challenge_expired")
        try:
            answers = dns.resolver.resolve(challenges[0][1], "TXT", lifetime=4)
            values = []
            for answer in answers:
                chunks = getattr(answer, "strings", None)
                values.append(b"".join(chunks).decode("utf-8") if chunks else answer.to_text().strip('"'))
        except dns.resolver.NXDOMAIN:
            values = []
        except dns.resolver.NoAnswer:
            values = []
        except (dns.exception.DNSException, TimeoutError):
            raise HTTPException(status_code=503, detail="dns_lookup_temporarily_unavailable") from None
        verified_challenge = None
        for challenge in challenges:
            expected_hash = challenge[2].strip()
            for value in values:
                candidate = value.removeprefix("picho-verification=")
                if hashlib.sha256(candidate.encode()).hexdigest() == expected_hash:
                    verified_challenge = challenge[0]
                    break
            if verified_challenge:
                break
        if verified_challenge is None:
            raise HTTPException(status_code=409, detail="domain_verification_record_not_found")
        connection.execute(
            """UPDATE picho.domain_verification_challenges SET verified_at=now() WHERE id=%s""",
            (verified_challenge,),
        )
        connection.execute(
            """UPDATE picho.domains SET status='verified',verified_at=now(),updated_at=now()
               WHERE id=%s AND customer_id=%s""",
            (domain_id, customer_id),
        )
        connection.execute(
            """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id)
               VALUES (%s,%s,'domain.verify','domain',%s)""",
            (customer_id, user_id, str(domain_id)),
        )
    return {"domain_id": str(domain[0]), "fqdn": domain[1], "status": "verified"}


async def persist_artifact(customer_id: UUID, user_id: str, upload: UploadFile) -> dict[str, Any]:
    max_bytes = 100 * 1024 * 1024
    root = Path(os.getenv("PICHO_ARTIFACT_ROOT", "/var/lib/picho/artifacts"))
    customer_dir = root / str(customer_id)
    customer_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".upload-", dir=customer_dir, delete=False) as handle:
            temporary_path = Path(handle.name)
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail="artifact_exceeds_100_mib_limit")
                digest.update(chunk)
                handle.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="empty_artifact")
        sha256 = digest.hexdigest()
        storage_key = f"{customer_id}/{sha256}"
        destination = root / storage_key
        if destination.exists():
            temporary_path.unlink(missing_ok=True)
        else:
            os.replace(temporary_path, destination)
        with psycopg.connect() as connection:
            row = connection.execute(
                """INSERT INTO picho.artifacts(customer_id,sha256,size_bytes,storage_key,uploaded_by)
                   VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (customer_id,sha256) DO UPDATE
                   SET sha256=EXCLUDED.sha256
                   WHERE picho.artifacts.size_bytes=EXCLUDED.size_bytes
                   RETURNING sha256,size_bytes,validation_status""",
                (customer_id, sha256, size, storage_key, user_id),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=409, detail="artifact_digest_size_conflict")
            connection.execute(
                """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id)
                   VALUES (%s,%s,'artifact.upload','artifact',%s)""",
                (customer_id, user_id, sha256),
            )
        return {"sha256": row[0].strip(), "size_bytes": row[1], "validation_status": row[2]}
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        await upload.close()


def create_deployment_record(
    customer_id: UUID, user_id: str, payload: DeploymentCreateRequest, idempotency_key: str
) -> dict[str, Any]:
    canonical = {
        "site_id": str(payload.site_id),
        "domain_id": str(payload.domain_id) if payload.domain_id else None,
        "artifact_sha256": payload.artifact_sha256,
        "artifact_size_bytes": payload.artifact_size_bytes,
    }
    fingerprint = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with psycopg.connect() as connection:
        site = connection.execute(
            """SELECT s.id,s.hosting_service_id FROM picho.sites s
               JOIN picho.hosting_services hs
                 ON hs.id=s.hosting_service_id AND hs.customer_id=s.customer_id
               WHERE s.id=%s AND s.customer_id=%s AND s.status='active' AND hs.status='active'""",
            (payload.site_id, customer_id),
        ).fetchone()
        if site is None:
            raise HTTPException(status_code=404, detail="active_site_not_found")
        artifact = connection.execute(
            """SELECT size_bytes,validation_status FROM picho.artifacts
               WHERE customer_id=%s AND sha256=%s""",
            (customer_id, payload.artifact_sha256),
        ).fetchone()
        if artifact is None or artifact[0] != payload.artifact_size_bytes:
            raise HTTPException(status_code=409, detail="uploaded_artifact_and_size_required")
        if artifact[1] == "rejected":
            raise HTTPException(status_code=409, detail="artifact_validation_rejected")
        if payload.domain_id is not None:
            domain = connection.execute(
                """SELECT id FROM picho.domains
                   WHERE id=%s AND customer_id=%s AND hosting_service_id=%s
                     AND status IN ('verified','active')""",
                (payload.domain_id, customer_id, site[1]),
            ).fetchone()
            if domain is None:
                raise HTTPException(status_code=409, detail="verified_domain_for_site_required")
        inserted = connection.execute(
            """INSERT INTO picho.deployments
               (customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,
                idempotency_key,request_fingerprint,requested_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (customer_id,idempotency_key) DO NOTHING
               RETURNING id""",
            (customer_id, payload.site_id, payload.domain_id, payload.artifact_sha256,
             payload.artifact_size_bytes, idempotency_key, fingerprint, user_id),
        ).fetchone()
        row = connection.execute(
            """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,
                      status,idempotency_key,request_fingerprint,created_at
               FROM picho.deployments WHERE customer_id=%s AND idempotency_key=%s""",
            (customer_id, idempotency_key),
        ).fetchone()
        if row[8] != fingerprint:
            raise HTTPException(status_code=409, detail="idempotency_key_reused_with_different_request")
        if artifact[1] == "validated" and row[6] == "requested":
            connection.execute(
                """UPDATE picho.deployments SET status='validated',updated_at=now()
                   WHERE id=%s AND customer_id=%s AND status='requested'""",
                (row[0], customer_id),
            )
            row = connection.execute(
                """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,
                          status,idempotency_key,request_fingerprint,created_at
                   FROM picho.deployments WHERE id=%s AND customer_id=%s""",
                (row[0], customer_id),
            ).fetchone()
        if inserted is not None:
            connection.execute(
                """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id)
                   VALUES (%s,%s,'deployment.request','deployment',%s)""",
                (customer_id, user_id, str(row[0])),
            )
    return {
        "id": str(row[0]), "customer_id": str(row[1]), "site_id": str(row[2]),
        "domain_id": str(row[3]) if row[3] else None, "artifact_sha256": row[4],
        "artifact_size_bytes": row[5], "status": row[6], "idempotency_key": row[7],
        "created_at": row[9], "execution_enabled": True,
        "published_path": f"/published/{customer_id}/{payload.site_id}/current/" if row[6] == "active" else None,
    }




def cancel_deployment_record(customer_id: UUID, user_id: str, deployment_id: UUID) -> dict[str, Any]:
    """Cancel a deployment only while it is waiting for publisher execution."""
    with psycopg.connect() as connection:
        row = connection.execute(
            """SELECT id,site_id,status FROM picho.deployments
               WHERE id=%s AND customer_id=%s FOR UPDATE""",
            (deployment_id, customer_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="deployment_not_found")
        if row[2] == "cancelled":
            return {"id": str(row[0]), "site_id": str(row[1]), "status": "cancelled"}
        if row[2] not in ("requested", "validated", "queued", "ready_to_publish"):
            raise HTTPException(status_code=409, detail="deployment_not_cancellable")
        updated = connection.execute(
            """UPDATE picho.deployments SET status='cancelled',updated_at=now()
               WHERE id=%s AND customer_id=%s
                 AND status IN ('requested','validated','queued','ready_to_publish')
               RETURNING id,site_id,status""",
            (deployment_id, customer_id),
        ).fetchone()
        if updated is None:
            raise HTTPException(status_code=409, detail="deployment_state_changed")
        connection.execute(
            """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id,details)
               VALUES (%s,%s,'deployment.cancel','deployment',%s,%s::jsonb)""",
            (customer_id, user_id, str(deployment_id), json.dumps({"previous_status": row[2]})),
        )
    return {"id": str(updated[0]), "site_id": str(updated[1]), "status": updated[2]}


def retry_deployment_record(
    customer_id: UUID, user_id: str, deployment_id: UUID, idempotency_key: str
) -> dict[str, Any]:
    """Create a new immutable deployment attempt for a failed operation."""
    fingerprint = hashlib.sha256(
        json.dumps({"action": "retry", "deployment_id": str(deployment_id)}, sort_keys=True).encode()
    ).hexdigest()
    with psycopg.connect() as connection:
        source = connection.execute(
            """SELECT d.id,d.site_id,d.domain_id,d.artifact_sha256,d.artifact_size_bytes,
                      d.publication_action,d.rollback_target_id,d.status,s.status,
                      COALESCE(dom.status::text,'missing')
               FROM picho.deployments d
               JOIN picho.sites s ON s.id=d.site_id AND s.customer_id=d.customer_id
               JOIN picho.hosting_services hs
                 ON hs.id=s.hosting_service_id AND hs.customer_id=s.customer_id
               LEFT JOIN picho.domains dom ON dom.id=d.domain_id AND dom.customer_id=d.customer_id
               WHERE d.id=%s AND d.customer_id=%s AND hs.status='active'""",
            (deployment_id, customer_id),
        ).fetchone()
        if source is None:
            raise HTTPException(status_code=404, detail="deployment_not_found")
        if source[7] != "failed":
            raise HTTPException(status_code=409, detail="only_failed_deployments_can_be_retried")
        if source[8] != "active":
            raise HTTPException(status_code=409, detail="site_not_active")
        if source[2] is not None and source[9] not in ("verified", "active"):
            raise HTTPException(status_code=409, detail="retry_domain_not_verified")
        artifact = connection.execute(
            """SELECT validation_status FROM picho.artifacts
               WHERE customer_id=%s AND sha256=%s""",
            (customer_id, source[3]),
        ).fetchone()
        if artifact is None or artifact[0] != "validated":
            raise HTTPException(status_code=409, detail="retry_artifact_not_validated")
        inserted = connection.execute(
            """INSERT INTO picho.deployments
               (customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,status,
                idempotency_key,request_fingerprint,requested_by,publication_action,
                rollback_target_id,retry_of_deployment_id)
               VALUES (%s,%s,%s,%s,%s,'validated',%s,%s,%s,%s,%s,%s)
               ON CONFLICT (customer_id,idempotency_key) DO NOTHING
               RETURNING id""",
            (customer_id, source[1], source[2], source[3], source[4],
             idempotency_key, fingerprint, user_id, source[5], source[6], deployment_id),
        ).fetchone()
        row = connection.execute(
            """SELECT id,site_id,status,publication_action,rollback_target_id,retry_of_deployment_id,
                      request_fingerprint
               FROM picho.deployments WHERE customer_id=%s AND idempotency_key=%s""",
            (customer_id, idempotency_key),
        ).fetchone()
        if row is None or row[6] != fingerprint:
            raise HTTPException(status_code=409, detail="idempotency_key_reused_with_different_request")
        if inserted is not None:
            connection.execute(
                """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id,details)
                   VALUES (%s,%s,'deployment.retry','deployment',%s,%s::jsonb)""",
                (customer_id, user_id, str(row[0]),
                 json.dumps({"retry_of_deployment_id": str(deployment_id)})),
            )
    return {
        "id": str(row[0]), "site_id": str(row[1]), "status": row[2],
        "publication_action": row[3],
        "rollback_target_id": str(row[4]) if row[4] else None,
        "retry_of_deployment_id": str(row[5]) if row[5] else None,
        "idempotency_key": idempotency_key, "execution_enabled": True,
    }


def create_rollback_record(
    customer_id: UUID, user_id: str, deployment_id: UUID, idempotency_key: str
) -> dict[str, Any]:
    canonical = {"action": "rollback", "target_deployment_id": str(deployment_id)}
    fingerprint = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with psycopg.connect() as connection:
        target = connection.execute(
            """SELECT d.id,d.site_id,d.domain_id,d.artifact_sha256,d.artifact_size_bytes,d.status,d.published_at,
                      COALESCE(d.rollback_target_id,d.id)
               FROM picho.deployments d
               JOIN picho.sites site ON site.id=d.site_id AND site.customer_id=d.customer_id
               JOIN picho.hosting_services hs
                 ON hs.id=site.hosting_service_id AND hs.customer_id=site.customer_id
               WHERE d.id=%s AND d.customer_id=%s AND d.published_at IS NOT NULL
                 AND d.status IN ('active','rolled_back')
                 AND site.status='active' AND hs.status='active'""",
            (deployment_id, customer_id),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="published_rollback_target_not_found")
        if target[5] == "active":
            raise HTTPException(status_code=409, detail="deployment_is_already_active")
        if target[2] is not None:
            domain = connection.execute(
                """SELECT status FROM picho.domains
                   WHERE id=%s AND customer_id=%s""",
                (target[2], customer_id),
            ).fetchone()
            if domain is None or domain[0] not in ("verified", "active"):
                raise HTTPException(status_code=409, detail="rollback_domain_not_verified")
        artifact = connection.execute(
            """SELECT validation_status FROM picho.artifacts
               WHERE customer_id=%s AND sha256=%s""",
            (customer_id, target[3]),
        ).fetchone()
        if artifact is None or artifact[0] != "validated":
            raise HTTPException(status_code=409, detail="rollback_artifact_not_validated")
        inserted = connection.execute(
            """INSERT INTO picho.deployments
               (customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,status,
                idempotency_key,request_fingerprint,requested_by,publication_action,rollback_target_id)
               VALUES (%s,%s,%s,%s,%s,'validated',%s,%s,%s,'rollback',%s)
               ON CONFLICT (customer_id,idempotency_key) DO NOTHING
               RETURNING id""",
            (customer_id, target[1], target[2], target[3], target[4],
             idempotency_key, fingerprint, user_id, target[7]),
        ).fetchone()
        row = connection.execute(
            """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,
                      status,idempotency_key,request_fingerprint,created_at,rollback_target_id
               FROM picho.deployments WHERE customer_id=%s AND idempotency_key=%s""",
            (customer_id, idempotency_key),
        ).fetchone()
        if row is None or row[8] != fingerprint:
            raise HTTPException(status_code=409, detail="idempotency_key_reused_with_different_request")
        if inserted is not None:
            connection.execute(
                """INSERT INTO picho.audit_events(customer_id,actor_user_id,action,resource_type,resource_id,details)
                   VALUES (%s,%s,'deployment.rollback.request','deployment',%s,%s::jsonb)""",
                (customer_id, user_id, str(row[0]), json.dumps({"rollback_target_id": str(deployment_id)})),
            )
    return {
        "id": str(row[0]), "customer_id": str(row[1]), "site_id": str(row[2]),
        "domain_id": str(row[3]) if row[3] else None, "artifact_sha256": row[4],
        "artifact_size_bytes": row[5], "status": row[6], "idempotency_key": row[7],
        "created_at": row[9], "publication_action": "rollback",
        "rollback_target_id": str(row[10]), "execution_enabled": True,
    }


def list_deployment_records(customer_id: UUID, site_id: UUID | None) -> list[dict[str, Any]]:
    with psycopg.connect() as connection:
        if site_id:
            rows = connection.execute(
                """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,status,created_at,
                          publication_action,rollback_target_id,published_at,publication_error,
                          health_check_status,health_checked_at,health_http_status,health_duration_ms,health_error
                   FROM picho.deployments WHERE customer_id=%s AND site_id=%s ORDER BY created_at DESC""",
                (customer_id, site_id),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,status,created_at,
                          publication_action,rollback_target_id,published_at,publication_error,
                          health_check_status,health_checked_at,health_http_status,health_duration_ms,health_error
                   FROM picho.deployments WHERE customer_id=%s ORDER BY created_at DESC""",
                (customer_id,),
            ).fetchall()
    return [{
        "id": str(r[0]), "customer_id": str(r[1]), "site_id": str(r[2]),
        "domain_id": str(r[3]) if r[3] else None, "artifact_sha256": r[4],
        "artifact_size_bytes": r[5], "status": r[6], "created_at": r[7],
        "execution_enabled": True,
        "published_path": f"/published/{r[1]}/{r[2]}/current/" if r[6] == "active" else None,
        "publication_action": r[8], "rollback_target_id": str(r[9]) if r[9] else None,
        "published_at": r[10], "publication_error": r[11], "health_check_status": r[12],
        "health_checked_at": r[13], "health_http_status": r[14], "health_duration_ms": r[15],
        "health_error": r[16],
    } for r in rows]




def get_site_deployment_status(customer_id: UUID, site_id: UUID, limit: int = 20) -> dict[str, Any]:
    """Return a tenant-scoped operational snapshot and recent deployment history."""
    columns = """id,domain_id,artifact_sha256,artifact_size_bytes,status,created_at,
                 publication_action,rollback_target_id,published_at,publication_error,
                 health_check_status,health_checked_at,health_http_status,health_duration_ms,health_error"""

    def serialize(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "id": str(row[0]), "domain_id": str(row[1]) if row[1] else None,
            "artifact_sha256": row[2], "artifact_size_bytes": row[3], "status": row[4],
            "created_at": row[5], "publication_action": row[6],
            "rollback_target_id": str(row[7]) if row[7] else None, "published_at": row[8],
            "publication_error": row[9], "health_check_status": row[10],
            "health_checked_at": row[11], "health_http_status": row[12],
            "health_duration_ms": row[13], "health_error": row[14],
        }

    with psycopg.connect() as connection:
        site = connection.execute(
            """SELECT id,name,slug,status,hosting_service_id,created_at
               FROM picho.sites WHERE id=%s AND customer_id=%s""",
            (site_id, customer_id),
        ).fetchone()
        if site is None:
            raise HTTPException(status_code=404, detail="site_not_found")
        rows = connection.execute(
            f"""SELECT {columns} FROM picho.deployments
                WHERE customer_id=%s AND site_id=%s
                ORDER BY created_at DESC,id DESC LIMIT %s""",
            (customer_id, site_id, limit),
        ).fetchall()
        active_row = connection.execute(
            f"""SELECT {columns} FROM picho.deployments
                WHERE customer_id=%s AND site_id=%s AND status='active'
                ORDER BY published_at DESC NULLS LAST,created_at DESC,id DESC LIMIT 1""",
            (customer_id, site_id),
        ).fetchone()
        successful_row = connection.execute(
            f"""SELECT {columns} FROM picho.deployments
                WHERE customer_id=%s AND site_id=%s AND published_at IS NOT NULL
                  AND health_check_status='healthy'
                ORDER BY published_at DESC,created_at DESC,id DESC LIMIT 1""",
            (customer_id, site_id),
        ).fetchone()
    history = [serialize(row) for row in rows]
    return {
        "site": {
            "id": str(site[0]), "name": site[1], "slug": site[2],
            "status": site[3], "hosting_service_id": str(site[4]), "created_at": site[5],
        },
        "current_deployment": serialize(active_row),
        "last_successful_deployment": serialize(successful_row),
        "history": history,
        "history_limit": limit,
        "returned_count": len(history),
        "failed_count": sum(1 for item in history if item["status"] == "failed"),
        "rollback_count": sum(1 for item in history if item["publication_action"] == "rollback"),
    }


@app.get("/internal/tls/authorize", include_in_schema=False)
def authorize_tls_domain(domain: str) -> dict[str, bool]:
    """Caddy on-demand TLS authorization; only live, DNS-verified domains qualify."""
    fqdn = domain.strip().lower().rstrip(".")
    if not _FQDN_RE.fullmatch(fqdn):
        raise HTTPException(status_code=404, detail="tls_domain_not_authorized")
    with psycopg.connect() as connection:
        eligible = connection.execute(
            """SELECT 1
               FROM picho.domains d
               JOIN picho.customers c ON c.id=d.customer_id
               JOIN picho.hosting_services hs
                 ON hs.id=d.hosting_service_id AND hs.customer_id=d.customer_id
               WHERE d.fqdn=%s AND d.status IN ('verified','active')
                 AND c.status='active' AND hs.status='active'
                 AND EXISTS (
                     SELECT 1 FROM picho.deployments dep
                     JOIN picho.sites s ON s.id=dep.site_id AND s.customer_id=dep.customer_id
                     WHERE dep.domain_id=d.id AND dep.customer_id=d.customer_id
                       AND dep.status='active' AND dep.published_at IS NOT NULL
                       AND s.status='active'
                 )
               LIMIT 1""",
            (fqdn,),
        ).fetchone()
    if eligible is None:
        raise HTTPException(status_code=404, detail="tls_domain_not_authorized")
    return {"authorized": True}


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
        "phase": "PH-04",
        "hosting_modes": ["shared", "dedicated"],
        "customer_provisioning_enabled": True,
        "customer_provisioning_scope": "platform_admin_operator_led_shared_static_beta",
        "authentication_routes_enabled": True,
        "site_project_api_enabled": True,
        "deployment_request_api_enabled": True,
        "artifact_ingestion_enabled": True,
        "isolated_artifact_validation_enabled": True,
        "static_publication_enabled": True,
        "deployment_rollback_enabled": True,
        "deployment_cancellation_enabled": True,
        "deployment_retry_enabled": True,
        "verified_domain_http_routing_enabled": True,
        "tls_automation_enabled": True,
        "deployment_execution_enabled": True,
        "domain_dns_verification_enabled": True,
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


@app.post(
    "/api/v1/admin/customers/provision",
    status_code=201,
    tags=["platform-admin"],
)
def provision_customer(
    payload: CustomerProvisionRequest,
    user: dict[str, Any] = Depends(require_platform_admin),
) -> dict[str, Any]:
    return provision_customer_record(payload, user["id"])


@app.get("/api/v1/admin/overview", tags=["platform-admin"])
def admin_overview(_user: dict[str, Any] = Depends(require_platform_admin)) -> dict[str, int]:
    with psycopg.connect() as connection:
        counts = {}
        for table, key in (
            ("customers", "customers"), ("hosting_services", "hosting_services"),
            ("server_nodes", "server_nodes"), ("users", "users"),
            ("sites", "sites"), ("deployments", "deployment_requests"),
        ):
            counts[key] = connection.execute(f"SELECT count(*) FROM picho.{table}").fetchone()[0]
    counts["provisioning_enabled"] = 1
    counts["deployment_execution_enabled"] = 1
    return counts


@app.get("/api/v1/customers/{customer_id}/context", tags=["customer"])
def customer_context(customer_id: UUID, user: dict[str, Any] = Depends(current_user)) -> dict[str, str]:
    role, customer_name = customer_membership(customer_id, user)
    return {"customer_id": str(customer_id), "customer_name": customer_name, "role": role}


@app.post("/api/v1/customers/{customer_id}/sites", status_code=201, tags=["sites"])
def create_site(
    customer_id: UUID, payload: SiteCreateRequest, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return create_site_record(customer_id, user["id"], payload)


@app.get("/api/v1/customers/{customer_id}/sites", tags=["sites"])
def list_sites(customer_id: UUID, user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    customer_membership(customer_id, user)
    return list_site_records(customer_id)


@app.post("/api/v1/customers/{customer_id}/domains", status_code=201, tags=["domains"])
def create_domain(
    customer_id: UUID, payload: DomainCreateRequest, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return create_domain_record(customer_id, user["id"], payload)


@app.get("/api/v1/customers/{customer_id}/domains", tags=["domains"])
def list_domains(
    customer_id: UUID, user: dict[str, Any] = Depends(current_user)
) -> list[dict[str, Any]]:
    customer_membership(customer_id, user)
    return list_domain_records(customer_id)


@app.post("/api/v1/customers/{customer_id}/domains/{domain_id}/verify", tags=["domains"])
def verify_domain(
    customer_id: UUID, domain_id: UUID, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return verify_domain_dns(customer_id, domain_id, user["id"])


@app.post("/api/v1/customers/{customer_id}/artifacts", status_code=201, tags=["artifacts"])
async def upload_artifact(
    customer_id: UUID,
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return await persist_artifact(customer_id, user["id"], file)




@app.get(
    "/api/v1/customers/{customer_id}/sites/{site_id}/deployment-status",
    tags=["deployments"],
)
def site_deployment_status(
    customer_id: UUID,
    site_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    customer_membership(customer_id, user)
    return get_site_deployment_status(customer_id, site_id, limit)

@app.post("/api/v1/customers/{customer_id}/deployments", status_code=202, tags=["deployments"])
def create_deployment(
    customer_id: UUID,
    payload: DeploymentCreateRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return create_deployment_record(customer_id, user["id"], payload, idempotency_key)



@app.post(
    "/api/v1/customers/{customer_id}/deployments/{deployment_id}/rollback",
    status_code=202, tags=["deployments"],
)
def rollback_deployment(
    customer_id: UUID,
    deployment_id: UUID,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return create_rollback_record(customer_id, user["id"], deployment_id, idempotency_key)



@app.post(
    "/api/v1/customers/{customer_id}/deployments/{deployment_id}/cancel",
    tags=["deployments"],
)
def cancel_deployment(
    customer_id: UUID,
    deployment_id: UUID,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return cancel_deployment_record(customer_id, user["id"], deployment_id)


@app.post(
    "/api/v1/customers/{customer_id}/deployments/{deployment_id}/retry",
    status_code=202,
    tags=["deployments"],
)
def retry_deployment(
    customer_id: UUID,
    deployment_id: UUID,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    require_writer(customer_id, user)
    return retry_deployment_record(customer_id, user["id"], deployment_id, idempotency_key)


@app.get("/api/v1/customers/{customer_id}/deployments/{deployment_id}", tags=["deployments"])
def get_deployment(
    customer_id: UUID,
    deployment_id: UUID,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    customer_membership(customer_id, user)
    with psycopg.connect() as connection:
        row = connection.execute(
            """SELECT id,customer_id,site_id,domain_id,artifact_sha256,artifact_size_bytes,status,created_at,
                      publication_action,rollback_target_id,published_at,publication_error,
                      health_check_status,health_checked_at,health_http_status,health_duration_ms,health_error
               FROM picho.deployments WHERE customer_id=%s AND id=%s""",
            (customer_id, deployment_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="deployment_not_found")
    return {
        "id": str(row[0]), "customer_id": str(row[1]), "site_id": str(row[2]),
        "domain_id": str(row[3]) if row[3] else None, "artifact_sha256": row[4],
        "artifact_size_bytes": row[5], "status": row[6], "created_at": row[7],
        "execution_enabled": True,
        "publication_action": row[8],
        "rollback_target_id": str(row[9]) if row[9] else None,
        "published_at": row[10], "publication_error": row[11], "health_check_status": row[12],
        "health_checked_at": row[13], "health_http_status": row[14], "health_duration_ms": row[15],
        "health_error": row[16],
    }


@app.get("/api/v1/customers/{customer_id}/deployments", tags=["deployments"])
def list_deployments(
    customer_id: UUID,
    site_id: UUID | None = None,
    user: dict[str, Any] = Depends(current_user),
) -> list[dict[str, Any]]:
    customer_membership(customer_id, user)
    return list_deployment_records(customer_id, site_id)



@app.get("/api/v1/customers", tags=["customer"])
def list_my_customers(user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    """Return only customer workspaces attached to the authenticated identity."""
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT c.id,c.name,c.slug,c.status,m.role::text,hs.id,hs.name,hs.status
               FROM picho.customer_memberships m
               JOIN picho.customers c ON c.id=m.customer_id
               LEFT JOIN picho.hosting_services hs
                 ON hs.customer_id=c.id AND hs.status='active'
               WHERE m.user_id=%s AND c.status='active'
               ORDER BY c.name""",
            (user["id"],),
        ).fetchall()
    workspaces: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row[0])
        if key not in workspaces:
            workspaces[key] = {
                "id": key, "name": row[1], "slug": row[2], "status": row[3],
                "role": row[4], "hosting_services": [],
            }
        if row[5] is not None:
            workspaces[key]["hosting_services"].append({
                "id": str(row[5]), "name": row[6], "status": row[7],
            })
    return list(workspaces.values())


@app.get("/api/v1/admin/customers", tags=["platform-admin"])
def admin_customers(_user: dict[str, Any] = Depends(require_platform_admin)) -> list[dict[str, Any]]:
    """Operator view of customer accounts and their active hosting services."""
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT c.id,c.name,c.slug,c.status,c.created_at,
                      count(DISTINCT m.user_id),count(DISTINCT s.id),
                      count(DISTINCT d.id),min(hs.name)
               FROM picho.customers c
               LEFT JOIN picho.customer_memberships m ON m.customer_id=c.id
               LEFT JOIN picho.hosting_services hs ON hs.customer_id=c.id
               LEFT JOIN picho.sites s ON s.customer_id=c.id
               LEFT JOIN picho.deployments d ON d.customer_id=c.id
               GROUP BY c.id,c.name,c.slug,c.status,c.created_at
               ORDER BY c.created_at DESC"""
        ).fetchall()
    return [{
        "id": str(r[0]), "name": r[1], "slug": r[2], "status": r[3],
        "created_at": r[4], "members": r[5], "sites": r[6],
        "deployments": r[7], "hosting_service": r[8],
    } for r in rows]



@app.get("/api/v1/admin/hosting-plans", tags=["platform-admin"])
def admin_hosting_plans(_user: dict[str, Any] = Depends(require_platform_admin)) -> list[dict[str, str]]:
    """Expose only active plan identifiers and supported hosting modes to operators."""
    with psycopg.connect() as connection:
        rows = connection.execute(
            """SELECT id,mode::text FROM picho.hosting_plans
               WHERE is_active=true ORDER BY mode::text,id"""
        ).fetchall()
    return [{"id": str(row[0]), "mode": row[1]} for row in rows]
