"""Operator-only inspection and controlled retry for the support notification outbox."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from app.tickets import _connect, _ticket


def notification_summary() -> dict[str, int]:
    """Return aggregate delivery counts without exposing recipient or ticket data."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT status, COUNT(*) AS count
                   FROM picho_notification_outbox
                   GROUP BY status"""
            )
            counts = {row["status"]: int(row["count"]) for row in cursor.fetchall()}
    return {status: counts.get(status, 0) for status in ("pending", "processing", "sent", "dead")}


def list_notifications(status: str | None = None, limit: int = 50,
                       offset: int = 0) -> list[dict[str, Any]]:
    """List operational metadata only; never return payload/message content."""
    query = """SELECT id,ticket_id,recipient_kind,recipient_email,event_type,status,
                      attempts,available_at,locked_at,sent_at,last_error,created_at
               FROM picho_notification_outbox"""
    params: tuple[Any, ...]
    if status:
        query += " WHERE status=%s"
        params = (status, limit, offset)
    else:
        params = (limit, offset)
    query += " ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s"
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return [_ticket(row) for row in cursor.fetchall()]


def retry_dead_notification(notification_id: UUID) -> dict[str, Any] | None:
    """Requeue one dead event in place; unique event key prevents duplicate events."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_notification_outbox
                   SET status='pending',attempts=0,available_at=NOW(),
                       locked_at=NULL,sent_at=NULL,last_error=NULL
                   WHERE id=%s AND status='dead'
                   RETURNING id,ticket_id,recipient_kind,recipient_email,event_type,
                             status,attempts,available_at,locked_at,sent_at,last_error,created_at""",
                (notification_id,),
            )
            row = cursor.fetchone()
            return _ticket(row) if row else None
