"""Tenant-scoped NS/TXT domain connection registration (PH-DOMAIN-01).

This layer records onboarding intent only. It deliberately performs no DNS,
Cloudflare, or mail-provider operations.
"""
from __future__ import annotations

import os
import ipaddress
import secrets
from urllib.parse import urlsplit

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
            # picho_domains is an internal verified-hostname projection created
            # only after this connection activates. It is not a registration
            # source and must never block the domain-connections lifecycle.
            # Mail-domain ownership remains separate and is still a hard conflict.
            cursor.execute(
                """SELECT 1 FROM picho_mail_domains WHERE domain_name=%s LIMIT 1""",
                (domain,),
            )
            if cursor.fetchone() is not None:
                raise ValueError("domain_already_registered")

            # A removed pending registration is a reusable tombstone. Reactivate
            # it in place so audit history, an existing Cloudflare zone, and
            # provider DNS records remain attached and untouched.
            cursor.execute(
                """SELECT id,tenant_id,connection_type,status,provider_zone_id
                   FROM picho_domain_connections WHERE hostname=%s FOR UPDATE""",
                (domain,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                if str(existing["tenant_id"]) != str(tenant_id) or existing["status"] != "disabled":
                    raise ValueError("domain_already_registered")
                if existing["provider_zone_id"] and existing["connection_type"] != connection_type:
                    raise ValueError("existing_cloudflare_zone_requires_ns_mode")
                reactivated_status = (
                    "awaiting_nameserver_delegation"
                    if connection_type == "ns" and existing["provider_zone_id"]
                    else status
                )
                cursor.execute(
                    """UPDATE picho_domain_connections
                       SET site_id=%s,connection_type=%s,status=%s,verification_token=%s,
                           provisioning_error=NULL,activation_error=NULL,
                           activation_checked_at=NULL,updated_at=NOW()
                       WHERE id=%s
                       RETURNING id,tenant_id,site_id,hostname,connection_type,status,
                                 provider_name,provider_zone_id,nameservers,provisioned_at,
                                 provisioning_attempts,provisioning_error,verification_token,
                                 activation_error,created_at,updated_at""",
                    (str(site_id) if site_id else None, connection_type, reactivated_status,
                     token, str(existing["id"])),
                )
                return cursor.fetchone()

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
                """SELECT id,site_id,hostname,connection_type,status,provider_name,provider_zone_id,
                          nameservers,provisioned_at,provisioning_attempts,
                          activation_checked_at,verification_token,created_at,updated_at
                   FROM picho_domain_connections
                   WHERE tenant_id=%s AND status <> 'disabled' ORDER BY created_at DESC""",
                (tenant_id,),
            )
            return list(cursor.fetchall())


@router.post("/api/v1/customer/domain-connections", status_code=201, tags=["customer domains"])
def customer_create_domain_connection(
    request: DomainConnectionRequest,
    identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        domain = create_domain_connection(
            identity["tenant_id"], request.hostname, request.connection_type, request.site_id
        )
        # Registration records onboarding intent only. Zone provisioning is
        # a separate explicit lifecycle action so a failed provider request
        # cannot make domain registration itself fail or lose the saved intent.
        return domain
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="site_not_found") from exc
    except ValueError as exc:
        status = 409 if str(exc) in {"domain_already_registered", "existing_cloudflare_zone_requires_ns_mode"} else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="domain_already_registered") from exc



def remove_domain_connection(connection_id: UUID, tenant_id: str) -> dict[str, object]:
    """Hide a pending/failed registration without deleting DNS, zones, or audit history."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,status FROM picho_domain_connections
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (str(connection_id), tenant_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise LookupError("domain_connection_not_found")
            if row["status"] == "active":
                raise ValueError("active_domain_connection_must_be_disabled_first")
            if row["status"] != "disabled":
                cursor.execute(
                    """UPDATE picho_domain_connections SET status='disabled',updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s RETURNING id,status""",
                    (str(connection_id), tenant_id),
                )
                row = cursor.fetchone()
            return {"id": str(row["id"]), "status": row["status"], "removed": True}


@router.delete("/api/v1/customer/domain-connections/{connection_id}", tags=["customer domains"])
def customer_remove_domain_connection(
    connection_id: UUID, identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        return remove_domain_connection(connection_id, identity["tenant_id"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="domain_connection_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@router.get("/api/v1/customer/domain-connections", tags=["customer domains"])
def customer_read_domain_connections(
    identity: dict = Depends(_customer_identity),
) -> list[dict[str, object]]:
    return list_domain_connections(identity["tenant_id"])



def _resolve_txt_values(record_name: str) -> list[str] | None:
    """Read public TXT answers; None means resolver failure, [] means no records."""
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 5.0
        resolver.timeout = 2.0
        answers = resolver.resolve(record_name, "TXT")
        return [b"".join(answer.strings).decode("utf-8", "replace") for answer in answers]
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except (dns.exception.DNSException, OSError, ValueError):
        return None


def txt_challenge_matches(token: str, values: list[str]) -> bool:
    """Require an exact TXT value match; partial or substring matches do not pass."""
    return bool(token) and token in values


def txt_challenge_status(token: str, values: list[str] | None) -> str:
    """Distinguish missing, conflicting and temporarily unavailable public DNS answers."""
    if values is None:
        return "unavailable"
    if not values:
        return "missing"
    return "verified" if txt_challenge_matches(token, values) else "conflict"


def _website_dns_instructions(hostname: str, site_id: str | None) -> dict[str, object]:
    """Return the exact A records a TXT-mode customer must add at their DNS provider."""
    if not site_id:
        return {"status": "not_associated", "message": "Associate this domain with a Picho website to receive website routing instructions."}
    raw_ipv4 = os.getenv("PICHO_PUBLIC_IPV4", "").strip()
    try:
        address = ipaddress.ip_address(raw_ipv4)
        if address.version != 4:
            raise ValueError("website_ipv4_target_invalid")
    except ValueError:
        return {"status": "target_unavailable", "message": "Picho's public IPv4 website target is not configured by the operator."}
    return {
        "status": "instructions_available",
        "records": [
            {"type": "A", "name": "@", "value": str(address)},
            {"type": "A", "name": "www", "value": str(address)},
        ],
        "picho_dns_writes": False,
        "message": "Add both A records at your current DNS provider. Keep the ownership TXT record in place. Picho will not change records in your external DNS zone.",
    }


def reconcile_txt_hosting(tenant_id: str, connection_id: UUID) -> dict[str, Any] | None:
    """Associate a verified TXT domain with its selected published website, without DNS writes."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_domain_connections SET activation_checked_at=NOW()
                   WHERE tenant_id=%s AND id=%s AND connection_type='txt' AND status='active'""",
                (tenant_id, str(connection_id)),
            )
            cursor.execute(
                """SELECT id,hostname,site_id,status
                   FROM picho_domain_connections
                   WHERE tenant_id=%s AND id=%s AND connection_type='txt'""",
                (tenant_id, str(connection_id)),
            )
            domain = cursor.fetchone()
            if domain is None:
                return None
            if domain["status"] != "active":
                return {"status": domain["status"], "hosting_status": "domain_not_verified"}
            site_id = domain["site_id"]
            if not site_id:
                cursor.execute(
                    """SELECT id FROM picho_sites
                       WHERE tenant_id=%s AND status='active'
                         AND published_release_id IS NOT NULL
                       ORDER BY created_at""",
                    (tenant_id,),
                )
                candidates = cursor.fetchall()
                if len(candidates) == 1:
                    site_id = candidates[0]["id"]
                    cursor.execute(
                        """UPDATE picho_domain_connections SET site_id=%s,updated_at=NOW()
                           WHERE id=%s AND tenant_id=%s AND connection_type='txt'
                             AND status='active' AND site_id IS NULL""",
                        (str(site_id), str(connection_id), tenant_id),
                    )
                else:
                    return {
                        "id": str(connection_id), "domain": domain["hostname"],
                        "connection_type": "txt", "status": "active", "verified": True,
                        "hosting_status": "awaiting_site_assignment",
                    }

            cursor.execute(
                """SELECT status,published_release_id FROM picho_sites
                   WHERE id=%s AND tenant_id=%s""",
                (str(site_id), tenant_id),
            )
            site = cursor.fetchone()
            if site is None:
                hosting_status = "site_unavailable"
            elif site["status"] == "suspended":
                hosting_status = "site_suspended"
            elif site["status"] != "active" or not site["published_release_id"]:
                hosting_status = "awaiting_publication"
            else:
                mapping_conflict = False
                for hosted_hostname in (
                    domain["hostname"],
                    "www." + domain["hostname"],
                ):
                    cursor.execute(
                        """INSERT INTO picho_domains
                           (id,tenant_id,site_id,hostname,verification_token,status,verified_at)
                           VALUES(%s,%s,%s,%s,%s,'verified',NOW())
                           ON CONFLICT(hostname) DO NOTHING""",
                        (str(uuid4()), tenant_id, str(site_id), hosted_hostname,
                         "picho-txt-verified:" + str(connection_id)),
                    )
                    cursor.execute(
                        """SELECT tenant_id,site_id,status FROM picho_domains WHERE hostname=%s""",
                        (hosted_hostname,),
                    )
                    mapping = cursor.fetchone()
                    if (mapping is None or str(mapping["tenant_id"]) != str(tenant_id)
                            or str(mapping["site_id"]) != str(site_id)
                            or mapping["status"] != "verified"):
                        mapping_conflict = True
                if mapping_conflict:
                    hosting_status = "domain_mapping_conflict"
                else:
                    hosting_status = "ready"

    return {
        "id": str(connection_id), "domain": domain["hostname"],
        "connection_type": "txt", "status": "active", "verified": True,
        "hosting_status": hosting_status,
        "website_routing_status": "customer_dns_required" if hosting_status == "ready" else "not_ready",
    }


def get_txt_domain_dns_instructions(
    tenant_id: str, connection_id: UUID
) -> dict[str, Any] | None:
    """Return only the ownership TXT challenge for a tenant-owned TXT connection."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,hostname,site_id,connection_type,status,verification_token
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
        "website_dns": _website_dns_instructions(
            row["hostname"], str(row["site_id"]) if row["site_id"] else None
        ),
        "mail_dns": {
            "instructions_endpoint": "/api/v1/customer/mail/domains/{mail_domain_id}/dns/records",
            "status_endpoint": "/api/v1/customer/mail/domains/{mail_domain_id}/dns/status",
            "message": "For an existing mail-domain registration, use its tenant-scoped DNS records and status endpoints. They provide external-provider instructions and read-only checks; do not use Cloudflare propagation for TXT mode.",
        },
    }


def verify_domain_connection(
    tenant_id: str, connection_id: UUID
) -> dict[str, Any] | None:
    """Dispatch verification using the persisted connection type.

    NS connections use the Cloudflare nameserver/authoritative-DNS activation
    checker. TXT connections use the external ownership challenge. The caller
    never chooses the verification mode.
    """
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT connection_type FROM picho_domain_connections
                   WHERE tenant_id=%s AND id=%s""",
                (tenant_id, str(connection_id)),
            )
            row = cursor.fetchone()
    if row is None:
        return None
    connection_type = row["connection_type"]
    if connection_type == "txt":
        return verify_txt_domain_connection(tenant_id, connection_id)
    if connection_type == "ns":
        # Local import avoids a module cycle: domain_activation owns the NS
        # checker while this module owns the shared customer API.
        from app.domain_activation import check_domain_activation
        return check_domain_activation(connection_id, tenant_id)
    raise ValueError("unsupported_domain_connection_type")


def verify_txt_domain_connection(
    tenant_id: str, connection_id: UUID
) -> dict[str, Any] | None:
    """Verify an externally published ownership TXT record without changing DNS."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,hostname,site_id,connection_type,status,verification_token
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
        return reconcile_txt_hosting(tenant_id, connection_id)
    if row["status"] != "pending_txt_verification":
        raise ValueError("txt_verification_not_pending")
    token = row["verification_token"]
    if not token:
        raise ValueError("txt_verification_token_unavailable")

    record_name = "_picho-verification." + row["hostname"]
    dns_status = txt_challenge_status(token, _resolve_txt_values(record_name))
    if dns_status != "verified":
        return {
            "id": str(row["id"]), "domain": row["hostname"],
            "connection_type": "txt", "status": "pending_txt_verification",
            "verified": False, "dns_status": dns_status,
        }

    current = None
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
            if verified is None:
                # A concurrent lifecycle change or token rotation must not be
                # overwritten by a stale DNS lookup.
                cursor.execute(
                    """SELECT id,hostname,connection_type,status
                       FROM picho_domain_connections
                       WHERE tenant_id=%s AND id=%s""",
                    (tenant_id, str(connection_id)),
                )
                current = cursor.fetchone()
    if verified is not None:
        result = reconcile_txt_hosting(tenant_id, connection_id)
        if result is not None:
            result["dns_status"] = "verified"
        return result
    if current is None:
        return None
    return {
        "id": str(current["id"]), "domain": current["hostname"],
        "connection_type": current["connection_type"],
        "status": current["status"],
        "verified": current["connection_type"] == "txt"
            and current["status"] == "active",
        "dns_status": "verified" if current["status"] == "active" else "changed_during_lookup",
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
        result = verify_domain_connection(identity["tenant_id"], connection_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="domain_connection_not_found")
    return result

def provision_ns_domain_connection(connection_id: UUID, tenant_id: str | None = None) -> dict[str, Any] | None:
    """Provision or safely retry a dedicated Cloudflare zone for an NS domain.

    When called for a customer, the tenant predicate is enforced in the locking
    query itself so a customer cannot provision another tenant's connection.
    """
    with _connect() as connection:
        with connection.cursor() as cursor:
            if tenant_id is None:
                cursor.execute("SELECT id,hostname,connection_type,status,provider_zone_id FROM picho_domain_connections WHERE id=%s FOR UPDATE", (str(connection_id),))
            else:
                cursor.execute("SELECT id,hostname,connection_type,status,provider_zone_id FROM picho_domain_connections WHERE id=%s AND tenant_id=%s FOR UPDATE", (str(connection_id), tenant_id))
            row = cursor.fetchone()
            if row is None:
                return None
            if row['connection_type'] != 'ns':
                raise ValueError('nameserver_provisioning_requires_ns_connection')
            if row['provider_zone_id']:
                cursor.execute("SELECT id,hostname,connection_type,status,provider_name,provider_zone_id,nameservers,provisioned_at,provisioning_attempts FROM picho_domain_connections WHERE id=%s", (str(connection_id),))
                existing = cursor.fetchone()
                try:
                    mode = cloudflare_dns.zone_ssl_mode(str(row['provider_zone_id']))
                    existing["ssl_mode"] = mode
                    existing["ssl_mode_status"] = "configured" if mode in {"full", "strict"} else "requires_review"
                except cloudflare_dns.CloudflareError:
                    existing["ssl_mode"] = None
                    existing["ssl_mode_status"] = "inspection_unavailable"
                return existing
            cursor.execute("UPDATE picho_domain_connections SET provisioning_attempts=provisioning_attempts+1,provisioning_error=NULL,updated_at=NOW() WHERE id=%s", (str(connection_id),))
            try:
                zone = cloudflare_dns.create_zone(row['hostname'])
            except cloudflare_dns.CloudflareError as exc:
                # Keep provider diagnostics operator-only. Customer-facing
                # status remains a Picho lifecycle state, never a vendor error.
                cursor.execute("UPDATE picho_domain_connections SET status='failed',provisioning_error=%s,updated_at=NOW() WHERE id=%s", (str(exc)[:240], str(connection_id)))
                return {
                    "id": str(connection_id),
                    "hostname": row["hostname"],
                    "connection_type": "ns",
                    "status": "failed",
                    "_http_error": "domain_setup_temporarily_unavailable",
                }
            import json
            cursor.execute("""UPDATE picho_domain_connections SET provider_name='cloudflare',provider_zone_id=%s,nameservers=%s::jsonb,status='awaiting_nameserver_delegation',provisioned_at=NOW(),provisioning_error=NULL,updated_at=NOW() WHERE id=%s RETURNING id,hostname,connection_type,status,provider_name,provider_zone_id,nameservers,provisioned_at,provisioning_attempts""", (zone['zone_id'], json.dumps(zone['nameservers']), str(connection_id)))
            provisioned = cursor.fetchone()
            provisioned["ssl_mode"] = zone.get("ssl_mode")
            provisioned["ssl_mode_status"] = zone.get("ssl_mode_status", "inspection_unavailable")
            return provisioned


@router.post("/api/v1/customer/domain-connections/{connection_id}/provision-zone", tags=["customer domains"])
def customer_provision_domain_zone(
    connection_id: UUID, identity: dict = Depends(_customer_identity),
) -> dict[str, object]:
    try:
        result = provision_ns_domain_connection(connection_id, identity["tenant_id"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is not None and result.get("_http_error"):
        raise HTTPException(status_code=503, detail=result["_http_error"])
    if result is None:
        raise HTTPException(status_code=404, detail="domain_connection_not_found")
    return result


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

@router.get("/api/v1/admin/domain-connections", tags=["admin domains"])
def operator_list_domain_connections(identity: dict = Depends(_operator_identity)) -> list[dict[str, Any]]:
    """List domain connection lifecycle and provider state for operator review."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT d.id,d.tenant_id,d.site_id,d.hostname,d.connection_type,d.status,
                          d.provider_name,d.provider_zone_id,d.nameservers,d.provisioned_at,
                          d.provisioning_attempts,d.provisioning_error,d.activation_checked_at,
                          d.activation_attempts,d.activation_error,d.created_at,d.updated_at,
                          t.name AS tenant_name
                   FROM picho_domain_connections d
                   LEFT JOIN picho_tenants t ON t.id=d.tenant_id
                   ORDER BY d.created_at DESC"""
            )
            return list(cursor.fetchall())
