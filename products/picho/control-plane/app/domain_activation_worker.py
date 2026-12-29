"""Periodic NS activation checks with gated, idempotent website DNS provisioning."""
from __future__ import annotations

import os
import time
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from app.domain_activation import check_domain_activation

POLL_SECONDS = 60
RETRY_AFTER_SECONDS = 300
BATCH_SIZE = 25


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


def due_activation_checks(limit: int = BATCH_SIZE) -> list[UUID]:
    """Return due NS checks and verified TXT domains awaiting website association.

    Active NS domains are periodically rechecked so a missing public IPv4
    configuration or a temporary DNS conflict can recover without manual repair.
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit_must_be_between_1_and_100")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id
                   FROM picho_domain_connections
                   WHERE (
                     (
                       connection_type='ns'
                       AND provider_name='cloudflare'
                       AND provider_zone_id IS NOT NULL
                       AND (
                         status='awaiting_nameserver_delegation'
                         OR status='active'
                         OR (
                           status='failed'
                           AND (
                             activation_error='cloudflare_zone_not_configured'
                             OR activation_error='cloudflare_api_unavailable'
                             OR activation_error LIKE 'cloudflare_api_error:429:%'
                             OR activation_error LIKE 'cloudflare_api_error:5__:%'
                           )
                         )
                       )
                     )
                     OR (
                       connection_type='txt'
                       AND status='active'
                       AND NOT EXISTS (
                         SELECT 1 FROM picho_domains d
                         WHERE lower(d.hostname)=lower(picho_domain_connections.hostname)
                           AND d.tenant_id=picho_domain_connections.tenant_id
                           AND d.status='verified'
                       )
                     )
                   )
                   AND (activation_checked_at IS NULL OR
                        activation_checked_at <= NOW() - (%s * INTERVAL '1 second'))
                   ORDER BY activation_checked_at NULLS FIRST, created_at
                   LIMIT %s""",
                (RETRY_AFTER_SECONDS, limit),
            )
            return [UUID(str(row["id"])) for row in cursor.fetchall()]


def domain_connection_type(connection_id: UUID) -> str | None:
    """Read the persisted mode so the worker cannot dispatch the wrong verifier."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT connection_type FROM picho_domain_connections WHERE id=%s",
                (str(connection_id),),
            )
            row = cursor.fetchone()
    return str(row["connection_type"]) if row else None


def process_due_activation_checks(limit: int = BATCH_SIZE) -> int:
    """Reconcile active website mappings and NS website A records."""
    from app.domain_connections import reconcile_txt_hosting

    checked = 0
    for connection_id in due_activation_checks(limit):
        try:
            connection_type = domain_connection_type(connection_id)
            if connection_type == "ns":
                check_domain_activation(connection_id)
            elif connection_type == "txt":
                reconcile_txt_hosting_for_worker(connection_id, reconcile_txt_hosting)
            else:
                continue
            checked += 1
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # A transient database/provider/DNS failure must not stop other checks.
            continue
    return checked


def reconcile_txt_hosting_for_worker(connection_id: UUID, reconcile) -> None:
    """Resolve the tenant from the connection row before invoking tenant-scoped reconciliation."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT tenant_id FROM picho_domain_connections WHERE id=%s AND connection_type='txt' AND status='active'",
                (str(connection_id),),
            )
            row = cursor.fetchone()
    if row:
        reconcile(str(row["tenant_id"]), connection_id)


def run_worker() -> None:
    while True:
        try:
            process_due_activation_checks()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Keep the worker alive across transient infrastructure failures.
            pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    run_worker()
