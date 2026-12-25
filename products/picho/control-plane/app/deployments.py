"""Declarative deployment intent storage. This module never starts workloads."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row

from app.schemas import DeploymentRequest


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


def request_fingerprint(request: DeploymentRequest) -> str:
    canonical = json.dumps(request.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_deployment(
    tenant_id: str, idempotency_key: str, request: DeploymentRequest
) -> tuple[dict[str, Any], bool]:
    """Create once per tenant/key; return (record, created)."""
    fingerprint = request_fingerprint(request)
    deployment_id = str(uuid4())
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO picho_deployments
                    (id, tenant_id, idempotency_key, request_hash, request, status)
                VALUES (%s, %s, %s, %s, %s::jsonb, 'queued')
                ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                RETURNING id, tenant_id, request, status, created_at, updated_at
                """,
                (
                    deployment_id,
                    tenant_id,
                    idempotency_key,
                    fingerprint,
                    json.dumps(request.model_dump(mode="json")),
                ),
            )
            record = cursor.fetchone()
            if record is not None:
                cursor.execute(
                    """
                    INSERT INTO picho_deployment_events
                        (id, deployment_id, tenant_id, event_type, actor, metadata)
                    VALUES (%s, %s, %s, 'deployment.intent.created', %s, %s::jsonb)
                    """,
                    (
                        str(uuid4()),
                        record["id"],
                        tenant_id,
                        tenant_id,
                        json.dumps({"request_hash": fingerprint}),
                    ),
                )
                return record, True
            cursor.execute(
                """
                SELECT id, tenant_id, request_hash, request, status, created_at, updated_at
                FROM picho_deployments
                WHERE tenant_id = %s AND idempotency_key = %s
                """,
                (tenant_id, idempotency_key),
            )
            existing = cursor.fetchone()
            if existing is None:
                raise RuntimeError("idempotent_deployment_lookup_failed")
            if existing["request_hash"] != fingerprint:
                raise ValueError("idempotency_key_reused_with_different_request")
            existing.pop("request_hash", None)
            return existing, False


def get_deployment(tenant_id: str, deployment_id: UUID) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, tenant_id, request, status, created_at, updated_at
                FROM picho_deployments
                WHERE tenant_id = %s AND id = %s
                """,
                (tenant_id, str(deployment_id)),
            )
            return cursor.fetchone()


def list_deployments(tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, tenant_id, request, status, created_at, updated_at
                FROM picho_deployments
                WHERE tenant_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (tenant_id, limit),
            )
            return list(cursor.fetchall())


def list_all_deployments(limit: int = 100) -> list[dict[str, Any]]:
    """Operator-only cross-tenant deployment listing."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,tenant_id,request,status,created_at,updated_at
                   FROM picho_deployments ORDER BY created_at DESC LIMIT %s""", (limit,)
            )
            return list(cursor.fetchall())


def count_all_deployments() -> int:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) AS total FROM picho_deployments")
            return int(cursor.fetchone()["total"])



def update_deployment(
    tenant_id: str, deployment_id: UUID, request: DeploymentRequest, actor: str
) -> dict[str, Any] | None:
    """Replace a queued intent atomically and record the actor and request fingerprint."""
    fingerprint = request_fingerprint(request)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id, status FROM picho_deployments
                   WHERE tenant_id=%s AND id=%s FOR UPDATE""",
                (tenant_id, str(deployment_id)),
            )
            current = cursor.fetchone()
            if current is None:
                return None
            if current["status"] != "queued":
                raise ValueError("deployment_not_editable")
            cursor.execute(
                """UPDATE picho_deployments
                   SET request=%s::jsonb, request_hash=%s, updated_at=NOW()
                   WHERE tenant_id=%s AND id=%s
                   RETURNING id,tenant_id,request,status,created_at,updated_at""",
                (json.dumps(request.model_dump(mode="json")), fingerprint, tenant_id, str(deployment_id)),
            )
            record = cursor.fetchone()
            cursor.execute(
                """INSERT INTO picho_deployment_events
                   (id,deployment_id,tenant_id,event_type,actor,metadata)
                   VALUES (%s,%s,%s,'deployment.intent.updated',%s,%s::jsonb)""",
                (str(uuid4()), str(deployment_id), tenant_id, actor,
                 json.dumps({"request_hash": fingerprint})),
            )
            return record


def cancel_deployment(tenant_id: str, deployment_id: UUID, actor: str) -> dict[str, Any] | None:
    """Cancel only a queued intent; a started workload cannot be cancelled here."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,status FROM picho_deployments
                   WHERE tenant_id=%s AND id=%s FOR UPDATE""",
                (tenant_id, str(deployment_id)),
            )
            current = cursor.fetchone()
            if current is None:
                return None
            if current["status"] != "queued":
                raise ValueError("deployment_not_cancellable")
            cursor.execute(
                """UPDATE picho_deployments SET status='cancelled',updated_at=NOW()
                   WHERE tenant_id=%s AND id=%s
                   RETURNING id,tenant_id,request,status,created_at,updated_at""",
                (tenant_id, str(deployment_id)),
            )
            record = cursor.fetchone()
            cursor.execute(
                """INSERT INTO picho_deployment_events
                   (id,deployment_id,tenant_id,event_type,actor,metadata)
                   VALUES (%s,%s,%s,'deployment.intent.cancelled',%s,'{}'::jsonb)""",
                (str(uuid4()), str(deployment_id), tenant_id, actor),
            )
            return record


def retry_deployment(tenant_id: str, deployment_id: UUID, actor: str) -> dict[str, Any] | None:
    """Re-queue a failed intent for a future executor; this does not start a workload."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,status FROM picho_deployments
                   WHERE tenant_id=%s AND id=%s FOR UPDATE""",
                (tenant_id, str(deployment_id)),
            )
            current = cursor.fetchone()
            if current is None:
                return None
            if current["status"] != "failed":
                raise ValueError("deployment_not_retryable")
            cursor.execute(
                """UPDATE picho_deployments SET status='queued',updated_at=NOW()
                   WHERE tenant_id=%s AND id=%s
                   RETURNING id,tenant_id,request,status,created_at,updated_at""",
                (tenant_id, str(deployment_id)),
            )
            record = cursor.fetchone()
            cursor.execute(
                """INSERT INTO picho_deployment_events
                   (id,deployment_id,tenant_id,event_type,actor,metadata)
                   VALUES (%s,%s,%s,'deployment.intent.retried',%s,'{}'::jsonb)""",
                (str(uuid4()), str(deployment_id), tenant_id, actor),
            )
            return record


def list_deployment_events(tenant_id: str, deployment_id: UUID) -> list[dict[str, Any]] | None:
    """Return immutable lifecycle events only for a tenant-owned intent."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM picho_deployments WHERE tenant_id=%s AND id=%s",
                (tenant_id, str(deployment_id)),
            )
            if cursor.fetchone() is None:
                return None
            cursor.execute(
                """SELECT id,event_type,actor,metadata,created_at
                   FROM picho_deployment_events
                   WHERE tenant_id=%s AND deployment_id=%s ORDER BY created_at,id""",
                (tenant_id, str(deployment_id)),
            )
            return list(cursor.fetchall())
