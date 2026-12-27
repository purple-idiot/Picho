"""Tenant-scoped customer DNS record management for NS-managed Cloudflare zones (PH-DOMAIN-05)."""
from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

from app.auth import current_identity
from app import cloudflare_dns

router = APIRouter(tags=["customer domains"])


def _customer(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "customer" or not identity.get("tenant_id"):
        raise HTTPException(status_code=403, detail="customer_account_required")
    return identity


def _operator(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "operator":
        raise HTTPException(status_code=403, detail="operator_account_required")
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
    data: dict[str, Any] | None = None
    ttl: int = Field(default=1, ge=1, le=86400)
    proxied: bool = False
    priority: int | None = Field(default=None, ge=0, le=65535)


class DeleteDNSRecordRequest(BaseModel):
    confirm: bool = Field(description="Must be true to confirm DNS record deletion.")


def _domain_context(connection_id: UUID, tenant_id: str) -> dict[str, Any]:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,tenant_id,hostname,connection_type,status,provider_name,provider_zone_id
                   FROM picho_domain_connections WHERE id=%s AND tenant_id=%s""",
                (str(connection_id), tenant_id),
            )
            row = cur.fetchone()
    if row is None:
        raise LookupError("domain_connection_not_found")
    if row["connection_type"] != "ns":
        raise ValueError("dns_management_requires_ns_connection")
    if row["provider_name"] != "cloudflare" or not row["provider_zone_id"]:
        raise ValueError("cloudflare_zone_not_provisioned")
    if row["status"] != "active":
        raise ValueError("nameserver_delegation_not_verified")
    return row


def _dns_name(value: Any, *, allow_wildcard: bool = False) -> str:
    """Normalize and validate an absolute DNS name without accepting empty labels."""
    if not isinstance(value, str):
        raise ValueError("dns_hostname_invalid")
    name = value.strip().rstrip(".").lower()
    if not name or len(name) > 253:
        raise ValueError("dns_hostname_invalid")
    labels = name.split(".")
    for index, label in enumerate(labels):
        if allow_wildcard and index == 0 and label == "*":
            continue
        if not label or len(label) > 63:
            raise ValueError("dns_hostname_invalid")
        if not re.fullmatch(r"[a-z0-9_-]+", label):
            raise ValueError("dns_hostname_invalid")
        if label.startswith("-") or label.endswith("-"):
            raise ValueError("dns_hostname_invalid")
    return name


def _validated_record(request: DNSRecordInput, hostname: str) -> dict[str, Any]:
    record = request.model_dump(exclude_none=True)
    name = _dns_name(record["name"], allow_wildcard=True)
    domain = _dns_name(hostname)
    if name != domain and not name.endswith("." + domain):
        raise ValueError("dns_name_outside_domain_zone")
    record["name"] = name
    kind = record["type"]
    if kind == "SRV":
        data = record.get("data")
        required = ("service", "proto", "name", "priority", "weight", "port", "target")
        if not isinstance(data, dict) or any(key not in data for key in required):
            raise ValueError("srv_data_required")
        for key in ("priority", "weight", "port"):
            if type(data[key]) is not int or not 0 <= data[key] <= 65535:
                raise ValueError("srv_numeric_fields_invalid")
        for key in ("service", "proto"):
            if not isinstance(data[key], str) or not re.fullmatch(r"_[a-z0-9-]{1,62}", data[key].lower()):
                raise ValueError("srv_service_or_protocol_invalid")
            data[key] = data[key].lower()
        data_name = _dns_name(data["name"])
        if data_name != domain and not data_name.endswith("." + domain):
            raise ValueError("srv_name_outside_domain_zone")
        target = data["target"]
        if target != ".":
            data["target"] = _dns_name(target)
        if "content" in record or "priority" in record:
            raise ValueError("srv_fields_invalid")
    else:
        content = str(record.get("content", "")).strip()
        if not content:
            raise ValueError("dns_record_content_required")
        record["content"] = content
        if "data" in record:
            raise ValueError("dns_record_data_not_allowed")
        if kind == "A":
            try:
                if ipaddress.ip_address(content).version != 4:
                    raise ValueError("dns_a_record_requires_ipv4")
            except ValueError as exc:
                raise ValueError("dns_a_record_requires_ipv4") from exc
        elif kind == "AAAA":
            try:
                if ipaddress.ip_address(content).version != 6:
                    raise ValueError("dns_aaaa_record_requires_ipv6")
            except ValueError as exc:
                raise ValueError("dns_aaaa_record_requires_ipv6") from exc
        elif kind in {"CNAME", "MX"}:
            try:
                ipaddress.ip_address(content)
            except ValueError:
                record["content"] = _dns_name(content)
            else:
                raise ValueError("dns_target_requires_hostname")
    if kind == "MX" and not isinstance(record.get("priority"), int):
        raise ValueError("mx_priority_required")
    if kind != "MX" and kind != "SRV" and "priority" in record:
        raise ValueError("priority_only_valid_for_mx")
    if record["ttl"] != 1 and record["ttl"] < 60:
        raise ValueError("dns_ttl_invalid")
    if record["proxied"] and kind not in {"A", "AAAA", "CNAME"}:
        raise ValueError("record_type_cannot_be_proxied")
    if record["proxied"] and (name == "mail." + domain or name == "webmail." + domain):
        raise ValueError("mail_records_must_be_dns_only")
    return record

def _audit_start(domain: dict[str, Any], actor: str, action: str, record_id: str | None,
                 record_type: str | None, record_name: str | None,
                 before: dict | None, after: dict | None) -> UUID:
    event_id = uuid4()
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO picho_domain_dns_audit
                   (id,tenant_id,domain_connection_id,actor_identifier,action,provider_record_id,
                    record_type,record_name,before_record,after_record,outcome)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,'pending')""",
                (str(event_id), str(domain["tenant_id"]), str(domain["id"]), actor, action,
                 record_id, record_type, record_name,
                 json.dumps(before) if before is not None else None,
                 json.dumps(after) if after is not None else None),
            )
    return event_id


def _audit_finish(event_id: UUID, outcome: str, error_code: str | None = None,
                  record: dict | None = None) -> None:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_domain_dns_audit
                   SET outcome=%s,error_code=%s,after_record=COALESCE(%s::jsonb,after_record),
                       completed_at=NOW() WHERE id=%s""",
                (outcome, error_code, json.dumps(record) if record is not None else None, str(event_id)),
            )


def _sync_managed_record(domain: dict[str, Any], record_id: str, record: dict | None) -> None:
    with connect() as db:
        with db.cursor() as cur:
            if record is None:
                cur.execute(
                    "DELETE FROM picho_domain_dns_records WHERE domain_connection_id=%s AND provider_record_id=%s",
                    (str(domain["id"]), record_id),
                )
            else:
                cur.execute(
                    """UPDATE picho_domain_dns_records SET record_type=%s,record_name=%s,
                       record_content=%s,record_data=%s::jsonb,ttl=%s,proxied=%s,priority=%s
                       WHERE domain_connection_id=%s AND provider_record_id=%s""",
                    (record.get("type"), record.get("name"), record.get("content"),
                     json.dumps(record.get("data")) if record.get("data") is not None else None,
                     record.get("ttl", 1), bool(record.get("proxied", False)), record.get("priority"),
                     str(domain["id"]), record_id),
                )


def list_customer_records(connection_id: UUID, tenant_id: str) -> list[dict[str, Any]]:
    domain = _domain_context(connection_id, tenant_id)
    return cloudflare_dns.list_zone_records(domain["provider_zone_id"])


def create_customer_record(connection_id: UUID, tenant_id: str, actor: str,
                           request: DNSRecordInput) -> dict[str, Any]:
    domain = _domain_context(connection_id, tenant_id)
    record = _validated_record(request, domain["hostname"])
    event_id = _audit_start(domain, actor, "create", None, record["type"], record["name"], None, record)
    try:
        result = cloudflare_dns.create_zone_record(domain["provider_zone_id"], record)
        provider_record = result["record"]
        _audit_finish(event_id, "succeeded", record=provider_record)
        return {"created": bool(result["created"]), "record": provider_record}
    except Exception as exc:
        _audit_finish(event_id, "failed", error_code=getattr(exc, "args", ["dns_provider_error"])[0])
        raise


def update_customer_record(connection_id: UUID, tenant_id: str, actor: str,
                           record_id: str, request: DNSRecordInput) -> dict[str, Any]:
    domain = _domain_context(connection_id, tenant_id)
    before = cloudflare_dns.get_zone_record(domain["provider_zone_id"], record_id)
    record = _validated_record(request, domain["hostname"])
    event_id = _audit_start(domain, actor, "update", record_id, before.get("type"),
                            before.get("name"), before, record)
    try:
        after = cloudflare_dns.update_zone_record(domain["provider_zone_id"], record_id, record)
        _sync_managed_record(domain, record_id, after)
        _audit_finish(event_id, "succeeded", record=after)
        return {"updated": True, "record": after}
    except Exception as exc:
        _audit_finish(event_id, "failed", error_code=getattr(exc, "args", ["dns_provider_error"])[0])
        raise


def delete_customer_record(connection_id: UUID, tenant_id: str, actor: str,
                           record_id: str) -> dict[str, Any]:
    domain = _domain_context(connection_id, tenant_id)
    before = cloudflare_dns.get_zone_record(domain["provider_zone_id"], record_id)
    event_id = _audit_start(domain, actor, "delete", record_id, before.get("type"),
                            before.get("name"), before, None)
    try:
        cloudflare_dns.delete_zone_record(domain["provider_zone_id"], record_id)
        _sync_managed_record(domain, record_id, None)
        _audit_finish(event_id, "succeeded")
        return {"deleted": True, "record_id": record_id}
    except Exception as exc:
        _audit_finish(event_id, "failed", error_code=getattr(exc, "args", ["dns_provider_error"])[0])
        raise


def list_customer_dns_audit(connection_id: UUID, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
    _domain_context(connection_id, tenant_id)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,actor_identifier,action,provider_record_id,record_type,record_name,
                          before_record,after_record,outcome,error_code,created_at,completed_at
                   FROM picho_domain_dns_audit
                   WHERE domain_connection_id=%s AND tenant_id=%s
                   ORDER BY created_at DESC LIMIT %s""",
                (str(connection_id), tenant_id, limit),
            )
            return list(cur.fetchall())


@router.get("/api/v1/customer/domain-connections/{connection_id}/dns-records")
def customer_list_dns_records(connection_id: UUID, identity: dict = Depends(_customer)) -> list[dict[str, Any]]:
    try:
        return list_customer_records(connection_id, identity["tenant_id"])
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(503, "dns_provider_unavailable") from exc


@router.post("/api/v1/customer/domain-connections/{connection_id}/dns-records", status_code=201)
def customer_create_dns_record(connection_id: UUID, request: DNSRecordInput,
                               identity: dict = Depends(_customer)) -> dict[str, Any]:
    try:
        return create_customer_record(connection_id, identity["tenant_id"], identity["sub"], request)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/api/v1/customer/domain-connections/{connection_id}/dns-records/{record_id}")
def customer_update_dns_record(connection_id: UUID, record_id: str, request: DNSRecordInput,
                               identity: dict = Depends(_customer)) -> dict[str, Any]:
    try:
        return update_customer_record(connection_id, identity["tenant_id"], identity["sub"], record_id, request)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/api/v1/customer/domain-connections/{connection_id}/dns-records/{record_id}")
def customer_delete_dns_record(connection_id: UUID, record_id: str, request: DeleteDNSRecordRequest,
                               identity: dict = Depends(_customer)) -> dict[str, Any]:
    if not request.confirm:
        raise HTTPException(422, "dns_record_deletion_confirmation_required")
    try:
        return delete_customer_record(connection_id, identity["tenant_id"], identity["sub"], record_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(409, str(exc)) from exc


def list_operator_dns_audit(connection_id: UUID, limit: int = 100) -> list[dict[str, Any]]:
    """Read DNS change history and provider failure codes for operator review."""
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                "SELECT id FROM picho_domain_connections WHERE id=%s",
                (str(connection_id),),
            )
            if cur.fetchone() is None:
                raise LookupError("domain_connection_not_found")
            cur.execute(
                """SELECT a.id,a.tenant_id,t.name AS tenant_name,d.hostname,
                          a.actor_identifier,a.action,a.provider_record_id,a.record_type,
                          a.record_name,a.before_record,a.after_record,a.outcome,
                          a.error_code,a.created_at,a.completed_at
                   FROM picho_domain_dns_audit a
                   JOIN picho_domain_connections d
                     ON d.id=a.domain_connection_id AND d.tenant_id=a.tenant_id
                   LEFT JOIN picho_tenants t ON t.id=a.tenant_id
                   WHERE a.domain_connection_id=%s
                   ORDER BY a.created_at DESC LIMIT %s""",
                (str(connection_id), limit),
            )
            return list(cur.fetchall())


@router.get("/api/v1/admin/domain-connections/{connection_id}/dns-audit")
def operator_read_dns_audit(
    connection_id: UUID, limit: int = 100,
    identity: dict = Depends(_operator),
) -> list[dict[str, Any]]:
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=422, detail="limit_out_of_range")
    try:
        return list_operator_dns_audit(connection_id, limit)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/v1/customer/domain-connections/{connection_id}/dns-audit")
def customer_read_dns_audit(connection_id: UUID, limit: int = 100,
                             identity: dict = Depends(_customer)) -> list[dict[str, Any]]:
    if limit < 1 or limit > 200:
        raise HTTPException(422, "limit_out_of_range")
    try:
        return list_customer_dns_audit(connection_id, identity["tenant_id"], limit)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
