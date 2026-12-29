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
    """Return pending NS connections whose last read-only check is stale."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit_must_be_between_1_and_100")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id
                   FROM picho_domain_connections
                   WHERE connection_type='ns'
                     AND provider_name='cloudflare'
                     AND provider_zone_id IS NOT NULL
                     AND (
                       status='awaiting_nameserver_delegation'
                       OR (
                         status='failed'
                         AND (
                           activation_error='cloudflare_zone_not_configured'
                           OR activation_error='cloudflare_api_unavailable'
                           OR activation_error LIKE 'cloudflare_api_error:429:%'
                           OR activation_error LIKE 'cloudflare_api_error:5__:%'
                         )
                       )
                       OR (
                         status='active'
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


def process_due_activation_checks(limit: int = BATCH_SIZE) -> int:
    """Retry eligible checks; website DNS writes remain explicitly configuration-gated."""
    checked = 0
    for connection_id in due_activation_checks(limit):
        try:
            check_domain_activation(connection_id)
            checked += 1
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # A transient database/provider/DNS failure must not stop other checks.
            continue
    return checked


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
