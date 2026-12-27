"""Customer-confirmed selective restoration of immutable Picho DNS defaults (PH-DOMAIN-06)."""
from __future__ import annotations

import json
import os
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


class RestoreDNSDefaultsRequest(BaseModel):
    confirm: bool
    snapshot_ids: list[UUID] = Field(min_length=1, max_length=50)


def _domain_context(connection_id: UUID, tenant_id: str) -> dict[str, Any]:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,tenant_id,hostname,connection_type,provider_name,provider_zone_id
                   FROM picho_domain_connections WHERE id=%s AND tenant_id=%s""",
                (str(connection_id), tenant_id),
            )
            domain = cur.fetchone()
    if domain is None:
        raise LookupError("domain_connection_not_found")
    if domain["connection_type"] != "ns":
        raise ValueError("dns_recovery_requires_ns_connection")
    if domain["provider_name"] != "cloudflare" or not domain["provider_zone_id"]:
        raise ValueError("cloudflare_zone_not_provisioned")
    return domain


def _snapshot_rows(connection_id: UUID, tenant_id: str) -> list[dict[str, Any]]:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,provider_record_id,active_provider_record_id,record_type,record_name,
                          record_content,record_data,ttl,proxied,priority
                   FROM picho_domain_dns_default_snapshots
                   WHERE domain_connection_id=%s AND tenant_id=%s
                   ORDER BY record_name,record_type""",
                (str(connection_id), tenant_id),
            )
            return list(cur.fetchall())


def _snapshot_record(row: dict[str, Any]) -> dict[str, Any]:
    record = {
        "type": row["record_type"],
        "name": row["record_name"],
        "ttl": row["ttl"],
        "proxied": row["proxied"],
    }
    if row["record_type"] == "SRV":
        record["data"] = row["record_data"]
    else:
        record["content"] = row["record_content"]
    if row["record_type"] == "MX":
        record["priority"] = row["priority"]
    return record


def _same_record(current: dict[str, Any], expected: dict[str, Any]) -> bool:
    return all([
        current.get("type") == expected.get("type"),
        str(current.get("name", "")).rstrip(".").lower() == str(expected.get("name", "")).rstrip(".").lower(),
        current.get("content") == expected.get("content"),
        current.get("data") == expected.get("data"),
        int(current.get("ttl", 1)) == int(expected.get("ttl", 1)),
        bool(current.get("proxied", False)) == bool(expected.get("proxied", False)),
        current.get("priority") == expected.get("priority"),
    ])


def _classify(row: dict[str, Any], records: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    expected = _snapshot_record(row)
    active_id = str(row["active_provider_record_id"])
    by_id = [item for item in records if str(item.get("id", "")) == active_id]
    if by_id:
        current = by_id[0]
        if (current.get("type") != expected["type"] or
                str(current.get("name", "")).rstrip(".").lower() != expected["name"]):
            return "conflict", current
        return ("unchanged" if _same_record(current, expected) else "modified"), current
    same_slot = [
        item for item in records
        if item.get("type") == expected["type"]
        and str(item.get("name", "")).rstrip(".").lower() == expected["name"]
    ]
    if same_slot:
        return "conflict", same_slot[0]
    return "missing", None


def preview_customer_dns_defaults(connection_id: UUID, tenant_id: str) -> dict[str, Any]:
    domain = _domain_context(connection_id, tenant_id)
    snapshots = _snapshot_rows(connection_id, tenant_id)
    records = cloudflare_dns.list_zone_records(domain["provider_zone_id"])
    items = []
    for row in snapshots:
        status, current = _classify(row, records)
        items.append({
            "snapshot_id": str(row["id"]),
            "type": row["record_type"],
            "name": row["record_name"],
            "status": status,
            "current_record": current,
            "default_record": _snapshot_record(row),
        })
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT COUNT(*) AS count FROM picho_domain_dns_records r
                   LEFT JOIN picho_domain_dns_default_snapshots s
                     ON s.domain_connection_id=r.domain_connection_id
                    AND s.active_provider_record_id=r.provider_record_id
                   WHERE r.domain_connection_id=%s AND s.id IS NULL""",
                (str(connection_id),),
            )
            legacy_count = int(cur.fetchone()["count"])
    return {
        "domain": domain["hostname"],
        "items": items,
        "legacy_snapshot_unavailable": legacy_count,
        "note": "Only immutable snapshots of records originally created by Picho can be restored. Existing/reused records and legacy records without a captured original snapshot are never overwritten.",
    }


def _audit_start(domain: dict[str, Any], snapshot_id: UUID, actor: str,
                 record_id: str, before: dict[str, Any] | None) -> UUID:
    event_id = uuid4()
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO picho_domain_dns_recovery_audit
                   (id,tenant_id,domain_connection_id,snapshot_id,actor_identifier,action,
                    provider_record_id,before_record,outcome)
                   VALUES (%s,%s,%s,%s,%s,'restore',%s,%s::jsonb,'pending')""",
                (str(event_id), str(domain["tenant_id"]), str(domain["id"]),
                 str(snapshot_id), actor, record_id,
                 json.dumps(before) if before is not None else None),
            )
    return event_id


def _audit_finish(event_id: UUID, outcome: str, after: dict[str, Any] | None = None,
                  error_code: str | None = None) -> None:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_domain_dns_recovery_audit
                   SET outcome=%s,after_record=%s::jsonb,error_code=%s,completed_at=NOW()
                   WHERE id=%s""",
                (outcome, json.dumps(after) if after is not None else None,
                 error_code, str(event_id)),
            )


def _sync_managed(domain: dict[str, Any], record_id: str, record: dict[str, Any]) -> None:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO picho_domain_dns_records
                   (id,domain_connection_id,provider_name,provider_record_id,record_type,
                    record_name,record_content,record_data,ttl,proxied,priority)
                   VALUES (%s,%s,'cloudflare',%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
                   ON CONFLICT (provider_name,provider_record_id) DO UPDATE SET
                     domain_connection_id=EXCLUDED.domain_connection_id,
                     record_type=EXCLUDED.record_type,record_name=EXCLUDED.record_name,
                     record_content=EXCLUDED.record_content,record_data=EXCLUDED.record_data,
                     ttl=EXCLUDED.ttl,proxied=EXCLUDED.proxied,priority=EXCLUDED.priority""",
                (str(uuid4()), str(domain["id"]), record_id, record["type"], record["name"],
                 record.get("content"),
                 json.dumps(record.get("data")) if record.get("data") is not None else None,
                 record.get("ttl", 1), bool(record.get("proxied", False)), record.get("priority")),
            )


def restore_customer_dns_defaults(connection_id: UUID, tenant_id: str, actor: str,
                                  snapshot_ids: list[UUID]) -> dict[str, Any]:
    domain = _domain_context(connection_id, tenant_id)
    snapshots = _snapshot_rows(connection_id, tenant_id)
    selected = {str(item) for item in snapshot_ids}
    by_id = {str(row["id"]): row for row in snapshots}
    if not selected or not selected.issubset(by_id):
        raise ValueError("dns_default_snapshot_not_found")
    records = cloudflare_dns.list_zone_records(domain["provider_zone_id"])
    plan = []
    for snapshot_id in selected:
        row = by_id[snapshot_id]
        status, current = _classify(row, records)
        if status == "conflict":
            raise ValueError("dns_default_restore_conflict_requires_manual_review")
        plan.append((row, status, current))
    results = []
    for row, status, current in plan:
        if status == "unchanged":
            results.append({"snapshot_id": str(row["id"]), "status": "unchanged"})
            continue
        before = current
        event_id = _audit_start(domain, row["id"], actor, str(row["active_provider_record_id"]), before)
        try:
            expected = _snapshot_record(row)
            if status == "missing":
                outcome = cloudflare_dns.create_zone_record(domain["provider_zone_id"], expected)
                restored = outcome["record"]
                if not outcome["created"]:
                    raise ValueError("dns_default_restore_race_requires_review")
                new_record_id = str(restored["id"])
                with connect() as db:
                    with db.cursor() as cur:
                        cur.execute(
                            """UPDATE picho_domain_dns_default_snapshots
                               SET active_provider_record_id=%s
                               WHERE id=%s AND tenant_id=%s""",
                            (new_record_id, str(row["id"]), tenant_id),
                        )
            else:
                restored = cloudflare_dns.update_zone_record(
                    domain["provider_zone_id"], str(row["active_provider_record_id"]), expected
                )
                new_record_id = str(row["active_provider_record_id"])
            _sync_managed(domain, new_record_id, restored)
            _audit_finish(event_id, "succeeded", restored)
            results.append({"snapshot_id": str(row["id"]), "status": "restored", "record": restored})
        except Exception as exc:
            _audit_finish(event_id, "failed", error_code=str(exc)[:160])
            raise
    return {"restored": sum(item["status"] == "restored" for item in results),
            "unchanged": sum(item["status"] == "unchanged" for item in results),
            "results": results}


@router.get("/api/v1/customer/domain-connections/{connection_id}/dns-defaults/preview")
def customer_preview_dns_defaults(connection_id: UUID,
                                  identity: dict = Depends(_customer)) -> dict[str, Any]:
    try:
        return preview_customer_dns_defaults(connection_id, identity["tenant_id"])
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(503, "dns_provider_unavailable") from exc


@router.post("/api/v1/customer/domain-connections/{connection_id}/dns-defaults/restore")
def customer_restore_dns_defaults(connection_id: UUID, request: RestoreDNSDefaultsRequest,
                                  identity: dict = Depends(_customer)) -> dict[str, Any]:
    if not request.confirm:
        raise HTTPException(422, "dns_default_restore_confirmation_required")
    try:
        return restore_customer_dns_defaults(
            connection_id, identity["tenant_id"], identity["sub"], request.snapshot_ids
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(409, "dns_default_restore_provider_error") from exc
