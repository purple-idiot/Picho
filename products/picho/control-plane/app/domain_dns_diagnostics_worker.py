"""Bounded periodic read-only DNS health checks for customer domains (PH-DOMAIN-08)."""
from __future__ import annotations

import os
import time
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from app.dns_diagnostics import diagnose_domain_connection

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


def due_dns_diagnostics(limit: int = BATCH_SIZE) -> list[tuple[UUID, str]]:
    """Return active or pending NS/TXT domains without a recent diagnostic snapshot."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit_must_be_between_1_and_100")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT d.id,d.tenant_id
                   FROM picho_domain_connections d
                   WHERE d.connection_type IN ('ns','txt')
                     AND d.status IN (
                         'active','awaiting_nameserver_delegation',
                         'pending_txt_verification'
                     )
                     AND NOT EXISTS (
                         SELECT 1
                         FROM picho_domain_dns_diagnostics x
                         WHERE x.domain_connection_id=d.id
                           AND x.checked_at > NOW() - (%s * INTERVAL '1 second')
                     )
                   ORDER BY d.updated_at ASC,d.created_at ASC
                   LIMIT %s""",
                (RETRY_AFTER_SECONDS, limit),
            )
            return [
                (UUID(str(row["id"])), str(row["tenant_id"]))
                for row in cursor.fetchall()
            ]


def process_due_dns_diagnostics(limit: int = BATCH_SIZE) -> int:
    """Run bounded public DNS reads and append snapshots; never writes DNS records."""
    checked = 0
    for connection_id, tenant_id in due_dns_diagnostics(limit):
        try:
            if diagnose_domain_connection(connection_id, tenant_id) is not None:
                checked += 1
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # A transient resolver, database or provider failure must not stop
            # checks for other customer domains in this batch.
            continue
    return checked


def run_worker() -> None:
    while True:
        try:
            process_due_dns_diagnostics()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Keep the worker alive across transient infrastructure failures.
            pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    run_worker()
