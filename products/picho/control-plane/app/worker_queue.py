"""PH-04 durable worker queue primitives; no customer code is executed here."""
from __future__ import annotations

import os
import re
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_WORKER_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$")
_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ALLOWED_TRANSITIONS = {
    "accepted": {"building", "failed"},
    "building": {"ready", "failed"},
}


class LeaseLost(RuntimeError):
    """Raised when a worker no longer owns the deployment lease."""


def validate_transition(current_status: str, new_status: str) -> bool:
    """Pure lifecycle guard used by the worker and unit tests."""
    return new_status in _ALLOWED_TRANSITIONS.get(current_status, set())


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


def claim_next(worker_id: str, lease_seconds: int = 60) -> dict[str, Any] | None:
    """Atomically lease one queued or expired job using SKIP LOCKED."""
    if not _WORKER_ID.fullmatch(worker_id):
        raise ValueError("invalid_worker_id")
    if not 15 <= lease_seconds <= 600:
        raise ValueError("lease_seconds_out_of_range")
    token = str(uuid4())
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                WITH exhausted AS (
                    UPDATE picho_deployments
                    SET status = 'failed',
                        last_error_code = 'worker_attempts_exhausted',
                        finished_at = NOW(),
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        updated_at = NOW()
                    WHERE status IN ('accepted', 'building')
                      AND lease_expires_at <= NOW()
                      AND attempt_count >= max_attempts
                    RETURNING id, tenant_id, lease_owner
                )
                INSERT INTO picho_deployment_events
                    (id, deployment_id, tenant_id, event_type, actor, metadata)
                SELECT gen_random_uuid(), id, tenant_id, 'deployment.status.failed',
                       COALESCE(lease_owner, 'picho-queue-reaper'),
                       '{"error_code":"worker_attempts_exhausted"}'::jsonb
                FROM exhausted
                """
            )
            cursor.execute(
                """
                SELECT id, tenant_id, request, attempt_count, max_attempts
                FROM picho_deployments
                WHERE (
                    status = 'queued'
                    OR (status IN ('accepted', 'building') AND lease_expires_at <= NOW())
                )
                  AND attempt_count < max_attempts
                ORDER BY created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """
            )
            job = cursor.fetchone()
            if job is None:
                return None
            cursor.execute(
                """
                UPDATE picho_deployments
                SET status = 'accepted',
                    attempt_count = attempt_count + 1,
                    lease_owner = %s,
                    lease_token = %s,
                    lease_expires_at = NOW() + (%s * INTERVAL '1 second'),
                    started_at = COALESCE(started_at, NOW()),
                    updated_at = NOW()
                WHERE id = %s
                RETURNING id, tenant_id, request, status, attempt_count,
                          max_attempts, lease_token, lease_expires_at
                """,
                (worker_id, token, lease_seconds, job["id"]),
            )
            claimed = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO picho_deployment_events
                    (id, deployment_id, tenant_id, event_type, actor, metadata)
                VALUES (%s, %s, %s, 'deployment.worker.claimed', %s, %s::jsonb)
                """,
                (str(uuid4()), job["id"], job["tenant_id"], worker_id,
                 Jsonb({"attempt": claimed["attempt_count"]})),
            )
            return claimed


def heartbeat(deployment_id: UUID, lease_token: UUID, lease_seconds: int = 60) -> bool:
    if not 15 <= lease_seconds <= 600:
        raise ValueError("lease_seconds_out_of_range")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE picho_deployments
                SET lease_expires_at = NOW() + (%s * INTERVAL '1 second'),
                    updated_at = NOW()
                WHERE id = %s AND lease_token = %s
                  AND status IN ('accepted', 'building')
                  AND lease_expires_at > NOW()
                """,
                (lease_seconds, str(deployment_id), str(lease_token)),
            )
            return cursor.rowcount == 1


def transition(
    deployment_id: UUID,
    lease_token: UUID,
    new_status: str,
    *,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Perform a token-fenced lifecycle transition and append its audit event."""
    if new_status not in {"building", "ready", "failed"}:
        raise ValueError("unsupported_worker_status")
    if error_code is not None and not _ERROR_CODE.fullmatch(error_code):
        raise ValueError("invalid_error_code")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT tenant_id, status, lease_owner
                FROM picho_deployments
                WHERE id = %s AND lease_token = %s AND lease_expires_at > NOW()
                FOR UPDATE
                """,
                (str(deployment_id), str(lease_token)),
            )
            current = cursor.fetchone()
            if current is None or not validate_transition(current["status"], new_status):
                raise LeaseLost("lease_missing_expired_or_transition_invalid")
            cursor.execute(
                """
                UPDATE picho_deployments
                SET status = %s,
                    last_error_code = %s,
                    finished_at = CASE WHEN %s IN ('ready', 'failed') THEN NOW() ELSE NULL END,
                    lease_owner = CASE WHEN %s IN ('ready', 'failed') THEN NULL ELSE lease_owner END,
                    lease_token = CASE WHEN %s IN ('ready', 'failed') THEN NULL ELSE lease_token END,
                    lease_expires_at = CASE WHEN %s IN ('ready', 'failed') THEN NULL ELSE lease_expires_at END,
                    updated_at = NOW()
                WHERE id = %s AND lease_token = %s
                RETURNING id, tenant_id, status, updated_at, finished_at
                """,
                (new_status, error_code, new_status, new_status, new_status,
                 new_status, str(deployment_id), str(lease_token)),
            )
            result = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO picho_deployment_events
                    (id, deployment_id, tenant_id, event_type, actor, metadata)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                (str(uuid4()), deployment_id, current["tenant_id"],
                 "deployment.status." + new_status, current["lease_owner"],
                 Jsonb({"error_code": error_code})),
            )
            return result
