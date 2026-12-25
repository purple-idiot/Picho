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
