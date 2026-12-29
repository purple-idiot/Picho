"""Explicit, additive DNS record provisioning for dedicated NS-managed domains (PH-DOMAIN-03)."""
from __future__ import annotations

import ipaddress
import json
import os
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

from app.auth import current_identity
from app import cloudflare_dns

router = APIRouter(tags=["admin domains"])


def operator(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    return identity


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


class DNSRecordInput(BaseModel):
    type: str = Field(pattern=r"^(A|AAAA|CNAME|MX|TXT|SRV)$")
    name: str = Field(min_length=1, max_length=253)
    content: str | None = Field(default=None, max_length=4096)
    data: dict | None = None
    ttl: int = Field(default=1, ge=1, le=86400)
    proxied: bool = False
    priority: int | None = Field(default=None, ge=0, le=65535)


class ProvisionDefaultsRequest(BaseModel):
    records: list[DNSRecordInput] = Field(min_length=1, max_length=50)


def provision_default_records(connection_id: UUID, records: list[DNSRecordInput]) -> dict:
    """Provision only explicitly supplied approved defaults into the assigned NS zone."""
    results = []
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,tenant_id,hostname,connection_type,status,provider_name,provider_zone_id
                   FROM picho_domain_connections WHERE id=%s FOR UPDATE""",
                (str(connection_id),),
            )
            domain = cur.fetchone()
            if not domain:
                raise LookupError("domain_connection_not_found")
            if domain["connection_type"] != "ns":
                raise ValueError("dns_provisioning_requires_ns_connection")
            if domain["provider_name"] != "cloudflare" or not domain["provider_zone_id"]:
                raise ValueError("cloudflare_zone_not_provisioned")
            if domain["status"] != "active":
                raise ValueError("nameserver_delegation_not_verified")
            hostname = domain["hostname"].rstrip(".").lower()
            zone_id = domain["provider_zone_id"]
            mail_records = [item for item in records if (
                item.type == "MX" or
                (item.type == "TXT" and (
                    item.name.rstrip(".").lower().startswith("_dmarc.") or
                    "._domainkey." in item.name.rstrip(".").lower() or
                    (item.content or "").lower().startswith("v=spf1")
                ))
            )]
            if mail_records:
                if os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").strip().lower() != "true":
                    raise ValueError("mail_service_not_enabled")
                if os.getenv("PICHO_MAIL_INBOUND_READY", "false").strip().lower() != "true":
                    raise ValueError("mail_inbound_readiness_not_approved")
                cur.execute(
                    "SELECT status FROM picho_mail_domains WHERE tenant_id=%s AND domain_name=%s",
                    (domain["tenant_id"], hostname),
                )
                mail_domain = cur.fetchone()
                if not mail_domain or mail_domain["status"] not in ("verified", "active"):
                    raise ValueError("mail_domain_not_selected_or_verified")
            for item in records:
                record = item.model_dump(exclude_none=True)
                name = record["name"].rstrip(".").lower()
                if name != hostname and not name.endswith("." + hostname):
                    raise ValueError("dns_name_outside_domain_zone")
                record["name"] = name
                outcome = cloudflare_dns.create_zone_record(zone_id, record)
                provider_record = outcome["record"]
                if outcome["created"]:
                    cur.execute(
                        """INSERT INTO picho_domain_dns_records
                           (id,domain_connection_id,provider_name,provider_record_id,
                            record_type,record_name,record_content,record_data,ttl,proxied,priority)
                           VALUES (%s,%s,'cloudflare',%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
                        (str(uuid4()), str(connection_id), provider_record["id"],
                         provider_record["type"], provider_record["name"],
                         provider_record.get("content"),
                         json.dumps(provider_record.get("data")) if provider_record.get("data") is not None else None,
                         provider_record.get("ttl", 1), bool(provider_record.get("proxied", False)),
                         provider_record.get("priority")),
                    )
                    cur.execute(
                        """INSERT INTO picho_domain_dns_default_snapshots
                           (id,tenant_id,domain_connection_id,provider_name,provider_record_id,active_provider_record_id,
                            record_type,record_name,record_content,record_data,ttl,proxied,priority)
                           VALUES (%s,%s,%s,'cloudflare',%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
                           ON CONFLICT (domain_connection_id,provider_record_id) DO NOTHING""",
                        (str(uuid4()), str(domain["tenant_id"]), str(connection_id),
                         provider_record["id"], provider_record["id"], provider_record["type"], provider_record["name"],
                         provider_record.get("content"),
                         json.dumps(provider_record.get("data")) if provider_record.get("data") is not None else None,
                         provider_record.get("ttl", 1), bool(provider_record.get("proxied", False)),
                         provider_record.get("priority")),
                    )
                results.append({
                    "type": provider_record.get("type"),
                    "name": provider_record.get("name"),
                    "created": outcome["created"],
                    "managed_by_picho": bool(outcome["created"]),
                })
    return {"status": "provisioned", "records": results,
            "message": "Exact existing records were reused without claiming ownership; conflicts were not overwritten."}


def provision_website_defaults(connection_id: UUID) -> dict:
    """Add the initial apex/www web-routing records for an activated NS domain.

    Only the explicitly configured public ingress addresses are used. Existing
    exact records are reused; conflicting customer records are never replaced.
    Mail records are intentionally outside this website-only operation.
    """
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT hostname FROM picho_domain_connections
                   WHERE id=%s AND connection_type='ns' AND status='active'""",
                (str(connection_id),),
            )
            domain = cur.fetchone()
    if domain is None:
        return {"status": "not_active", "records": []}

    hostname = str(domain["hostname"]).rstrip(".").lower()
    ipv4 = os.getenv("PICHO_PUBLIC_IPV4", "").strip()
    ipv6 = os.getenv("PICHO_PUBLIC_IPV6", "").strip()
    if not ipv4:
        return {"status": "target_unavailable", "records": [],
                "message": "PICHO_PUBLIC_IPV4 is not configured."}
    try:
        if ipaddress.ip_address(ipv4).version != 4:
            raise ValueError("website_ipv4_target_invalid")
        if ipv6 and ipaddress.ip_address(ipv6).version != 6:
            raise ValueError("website_ipv6_target_invalid")
    except ValueError as exc:
        return {"status": "target_invalid", "records": [], "message": str(exc)}

    records = [
        DNSRecordInput(type="A", name=hostname, content=ipv4, ttl=1, proxied=True),
        DNSRecordInput(type="A", name="www." + hostname, content=ipv4, ttl=1, proxied=True),
    ]
    if ipv6:
        records.extend([
            DNSRecordInput(type="AAAA", name=hostname, content=ipv6, ttl=1, proxied=True),
            DNSRecordInput(type="AAAA", name="www." + hostname, content=ipv6, ttl=1, proxied=True),
        ])
    try:
        result = provision_default_records(connection_id, records)
    except cloudflare_dns.CloudflareError as exc:
        detail = str(exc)
        return {
            "status": "conflict_requires_review" if "conflict" in detail else "provider_error",
            "records": [], "message": detail[:240],
        }
    created = any(item["created"] for item in result["records"])
    return {
        "status": "created" if created else "already_configured",
        "records": result["records"],
        "message": result["message"],
    }


@router.post("/api/v1/admin/domain-connections/{connection_id}/provision-default-records")
def operator_provision_default_records(
    connection_id: UUID,
    request: ProvisionDefaultsRequest,
    identity: dict = Depends(operator),
) -> dict:
    try:
        return provision_default_records(connection_id, request.records)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        detail = str(exc)
        status = 409 if "conflict" in detail else 503
        raise HTTPException(status, detail) from exc
