"""Tenant-scoped NS/TXT domain connection registration (PH-DOMAIN-01).

This layer records onboarding intent only. It deliberately performs no DNS,
Cloudflare, or mail-provider operations.
"""
from __future__ import annotations

import os
import secrets

import dns.exception
import dns.resolver
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from app.auth import current_identity
from app.domains import normalize_domain
from app import cloudflare_dns

router = APIRouter()


def _operator_identity(identity: dict = Depends(current_identity)) -> dict:
    if identity.get('role') != 'operator':
        raise HTTPException(status_code=403, detail='operator_account_required')
    return identity


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def _customer_identity(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "customer" or not identity.get("tenant_id"):
        raise HTTPException(status_code=403, detail="customer_account_required")
    return identity


class DomainConnectionRequest(BaseModel):
    hostname: str = Field(min_length=3, max_length=253)
    connection_type: str = Field(pattern=r"^(ns|txt)$")
    site_id: UUID | None = None


def create_domain_connection(
    tenant_id: str, hostname: str, connection_type: str, site_id: UUID | None = None
) -> dict[str, Any]:
    """Create an NS or TXT onboarding intent without touching provider DNS."""
    if connection_type not in ("ns", "txt"):
        raise ValueError("invalid_connection_type")
    domain = normalize_domain(hostname)
    token = "picho-verify=" + secrets.token_urlsafe(24) if connection_type == "txt" else None
    status = "pending_zone_provisioning" if connection_type == "ns" else "pending_txt_verification"
    with _connect() as connection:
        with connection.cursor() as cursor:
            if site_id is not None:
                cursor.execute(
                    "SELECT id FROM picho_sites WHERE tenant_id=%s AND id=%s",
                    (tenant_id, str(site_id)),
                )
                if cursor.fetchone() is None:
                    raise LookupError("site_not_found")
            # Do not create a second ownership record where the legacy website
            # or mail domain model already claims this hostname.
            cursor.execute(
                """SELECT 1 FROM picho_domains WHERE hostname=%s
                   UNION ALL
                   SELECT 1 FROM picho_mail_domains WHERE domain_name=%s
                   UNION ALL
                   SELECT 1 FROM picho_domain_connections WHERE hostname=%s
                   LIMIT 1""",
                (domain, domain, domain),
            )
            if cursor.fetchone() is not None:
                raise ValueError("domain_already_registered")
            cursor.execute(
                """INSERT INTO picho_domain_connections
                   (id, tenant_id, site_id, hostname, connection_type, status, verification_token)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id,tenant_id,site_id,hostname,connection_type,status,
                             verification_token,created_at,updated_at""",
                (str(uuid4()), tenant_id, str(site_id) if site_id else None,
                 domain, connection_type, status, token),
            )
            return cursor.fetchone()


def list_domain_connections(tenant_id: str) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,site_id,hostname,connection_type,status,provider_name,
                          nameservers,provisioned_at,
                          activation_checked_at,activation_error,
                          verification_token,created_at,updated_at
                   FROM picho_domain_connections
                   WHERE tenant_id=%s ORDER BY created_at DESC""",
                (tenant_id,),
            )
            return list(cursor.fetchall())


@router.post("/api/v1/customer/domain-connections", status_code=201, tags=["customer domains"])
def customer_create_domain_connection(
    request: DomainConnectionRequest,
    identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        return create_domain_connection(
            identity["tenant_id"], request.hostname, request.connection_type, request.site_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="site_not_found") from exc
    except ValueError as exc:
        status = 409 if str(exc) == "domain_already_registered" else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="domain_already_registered") from exc


@router.get("/api/v1/customer/domain-connections", tags=["customer domains"])
def customer_read_domain_connections(
    identity: dict = Depends(_customer_identity),
) -> list[dict[str, object]]:
    return list_domain_connections(identity["tenant_id"])



def _resolve_txt_values(record_name: str) -> list[str]:
    """Read public TXT answers from recursive DNS; never writes provider DNS."""
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 5.0
        resolver.timeout = 2.0
        answers = resolver.resolve(record_name, "TXT")
        values = []
        for answer in answers:
            values.append(
                b"".join(answer.strings).decode("utf-8", "replace")
            )
        return values
    except (dns.exception.DNSException, OSError, ValueError):
        return []


def txt_challenge_matches(token: str, values: list[str]) -> bool:
    """Require an exact TXT value match; partial or substring matches do not pass."""
    return bool(token) and token in values


def get_txt_domain_dns_instructions(
    tenant_id: str, connection_id: UUID
) -> dict[str, Any] | None:
    """Return only the ownership TXT challenge for a tenant-owned TXT connection."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,hostname,connection_type,status,verification_token
                   FROM picho_domain_connections
                   WHERE tenant_id=%s AND id=%s""",
                (tenant_id, str(connection_id)),
            )
            row = cursor.fetchone()
    if row is None:
        return None
    if row["connection_type"] != "txt":
        raise ValueError("txt_instructions_require_txt_connection")
    if not row["verification_token"]:
        raise ValueError("txt_verification_token_unavailable")
    return {
        "id": str(row["id"]),
        "domain": row["hostname"],
        "connection_type": "txt",
        "status": row["status"],
        "record_type": "TXT",
        "record_name": "_picho-verification." + row["hostname"],
        "record_value": row["verification_token"],
        "purpose": "Prove domain ownership. Add this TXT record at your current DNS provider.",
        "dns_management": "external_customer_managed",
        "picho_dns_writes": False,
    }


def verify_txt_domain_connection(
    tenant_id: str, connection_id: UUID
) -> dict[str, Any] | None:
    """Verify an externally published ownership TXT record without changing DNS."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,hostname,connection_type,status,verification_token
                   FROM picho_domain_connections
                   WHERE tenant_id=%s AND id=%s""",
                (tenant_id, str(connection_id)),
            )
            row = cursor.fetchone()
    if row is None:
        return None
    if row["connection_type"] != "txt":
        raise ValueError("txt_verification_requires_txt_connection")
    if row["status"] == "active":
        return {
            "id": str(row["id"]), "domain": row["hostname"],
            "connection_type": "txt", "status": "active", "verified": True,
        }
    if row["status"] != "pending_txt_verification":
        raise ValueError("txt_verification_not_pending")
    token = row["verification_token"]
    if not token:
        raise ValueError("txt_verification_token_unavailable")

    record_name = "_picho-verification." + row["hostname"]
    found = txt_challenge_matches(token, _resolve_txt_values(record_name))
    if not found:
        return {
            "id": str(row["id"]), "domain": row["hostname"],
            "connection_type": "txt", "status": "pending_txt_verification",
            "verified": False,
        }

    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_domain_connections
                   SET status='active',updated_at=NOW()
                   WHERE tenant_id=%s AND id=%s AND connection_type='txt'
                     AND status='pending_txt_verification'
                     AND verification_token=%s
                   RETURNING id,hostname,status""",
                (tenant_id, str(connection_id), token),
            )
            verified = cursor.fetchone()
            if verified is not None:
                return {
                    "id": str(verified["id"]), "domain": verified["hostname"],
                    "connection_type": "txt", "status": "active", "verified": True,
                }
            # A concurrent lifecycle change or token rotation must not be
            # overwritten by a stale DNS lookup.
            cursor.execute(
                """SELECT id,hostname,connection_type,status
                   FROM picho_domain_connections
                   WHERE tenant_id=%s AND id=%s""",
                (tenant_id, str(connection_id)),
            )
            current = cursor.fetchone()
            if current is None:
                return None
            return {
                "id": str(current["id"]), "domain": current["hostname"],
                "connection_type": current["connection_type"],
                "status": current["status"],
                "verified": current["connection_type"] == "txt"
                    and current["status"] == "active",
            }


@router.get(
    "/api/v1/customer/domain-connections/{connection_id}/dns-instructions",
    tags=["customer domains"],
)
def customer_txt_dns_instructions(
    connection_id: UUID,
    identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        result = get_txt_domain_dns_instructions(identity["tenant_id"], connection_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="domain_connection_not_found")
    return result


@router.post(
    "/api/v1/customer/domain-connections/{connection_id}/verify",
    tags=["customer domains"],
)
def customer_verify_txt_domain_connection(
    connection_id: UUID,
    identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        result = verify_txt_domain_connection(identity["tenant_id"], connection_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="domain_connection_not_found")
    return result

def provision_ns_domain_connection(connection_id: UUID) -> dict[str, Any] | None:
    """Provision or safely retry a dedicated Cloudflare zone for an NS domain."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id,hostname,connection_type,status,provider_zone_id FROM picho_domain_connections WHERE id=%s FOR UPDATE", (str(connection_id),))
            row = cursor.fetchone()
            if row is None:
                return None
            if row['connection_type'] != 'ns':
                raise ValueError('nameserver_provisioning_requires_ns_connection')
            if row['provider_zone_id']:
                cursor.execute("SELECT id,hostname,connection_type,status,provider_name,provider_zone_id,nameservers,provisioned_at,provisioning_attempts FROM picho_domain_connections WHERE id=%s", (str(connection_id),))
                return cursor.fetchone()
            cursor.execute("UPDATE picho_domain_connections SET provisioning_attempts=provisioning_attempts+1,provisioning_error=NULL,updated_at=NOW() WHERE id=%s", (str(connection_id),))
            try:
                zone = cloudflare_dns.create_zone(row['hostname'])
            except cloudflare_dns.CloudflareError as exc:
                cursor.execute("UPDATE picho_domain_connections SET status='failed',provisioning_error=%s,updated_at=NOW() WHERE id=%s", (str(exc)[:240], str(connection_id)))
                # Return normally so the connection context commits the failed
                # state. The HTTP layer converts this result into a 503 only
                # after the transaction has exited successfully.
                return {
                    "id": str(connection_id),
                    "hostname": row["hostname"],
                    "connection_type": "ns",
                    "status": "failed",
                    "provisioning_error": str(exc)[:240],
                    "provisioning_attempts": None,
                    "_http_error": "cloudflare_zone_provisioning_failed",
                }
            import json
            cursor.execute("""UPDATE picho_domain_connections SET provider_name='cloudflare',provider_zone_id=%s,nameservers=%s::jsonb,status='awaiting_nameserver_delegation',provisioned_at=NOW(),provisioning_error=NULL,updated_at=NOW() WHERE id=%s RETURNING id,hostname,connection_type,status,provider_name,provider_zone_id,nameservers,provisioned_at,provisioning_attempts""", (zone['zone_id'], json.dumps(zone['nameservers']), str(connection_id)))
            return cursor.fetchone()


@router.post('/api/v1/admin/domain-connections/{connection_id}/provision-zone', tags=['admin domains'])
def operator_provision_domain_zone(connection_id: UUID, identity: dict = Depends(_operator_identity)) -> dict[str, object]:
    try:
        result = provision_ns_domain_connection(connection_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is not None and result.get("_http_error"):
        raise HTTPException(status_code=503, detail=result["_http_error"])
    if result is None:
        raise HTTPException(status_code=404, detail='domain_connection_not_found')
    return result