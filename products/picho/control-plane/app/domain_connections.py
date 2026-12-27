"""Tenant-scoped NS/TXT domain connection registration (PH-DOMAIN-01).

This layer records onboarding intent only. It deliberately performs no DNS,
Cloudflare, or mail-provider operations.
"""
from __future__ import annotations

import os
import secrets
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from app.auth import current_identity
from app.domains import normalize_domain

router = APIRouter()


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
                """SELECT id,site_id,hostname,connection_type,status,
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
