"""Durable outbox worker for PH-10.3.2 support-ticket email."""
from __future__ import annotations

import os
import time
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.email_delivery import send_support_notification


MAX_ATTEMPTS = 8
POLL_SECONDS = 5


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


def claim_notification() -> dict[str, Any] | None:
    """Claim one ready event; expired worker leases are safely reclaimable."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """WITH candidate AS (
                       SELECT id FROM picho_notification_outbox
                       WHERE (status='pending' AND available_at <= NOW())
                          OR (status='processing' AND locked_at < NOW() - INTERVAL '2 minutes')
                       ORDER BY created_at
                       FOR UPDATE SKIP LOCKED LIMIT 1
                   )
                   UPDATE picho_notification_outbox AS event
                   SET status='processing', locked_at=NOW(), attempts=attempts+1
                   FROM candidate
                   WHERE event.id=candidate.id
                   RETURNING event.id,event.ticket_id,event.recipient_kind,
                             event.recipient_email,event.event_type,event.payload,
                             event.attempts""",
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return {key: (str(value) if key in ("id", "ticket_id") else value)
                    for key, value in row.items()}


def _message(event: dict[str, Any]) -> tuple[str, str, str]:
    ticket_id = event["ticket_id"]
    subject = str(event["payload"].get("subject", "Support request"))
    base_url = os.getenv("PICHO_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not base_url.startswith(("https://", "http://")):
        raise RuntimeError("support_notification_public_url_not_configured")
    link = f"{base_url}/"
    if event["event_type"] == "ticket_created":
        heading = "A new Picho support ticket was created."
    elif event["event_type"] == "customer_replied":
        heading = "A customer replied to a Picho support ticket."
    elif event["event_type"] == "sla_response_breached":
        heading = "A Picho support ticket has breached its first-response SLA."
    elif event["event_type"] == "sla_resolution_breached":
        heading = "A Picho support ticket has breached its resolution SLA."
    elif event["event_type"] == "sla_response_warning":
        heading = "A Picho support ticket is approaching its first-response SLA deadline."
    elif event["event_type"] == "sla_resolution_warning":
        heading = "A Picho support ticket is approaching its resolution SLA deadline."
    elif event["event_type"] == "sla_response_escalated":
        heading = "A Picho support ticket has reached a first-response escalation level."
    elif event["event_type"] == "sla_resolution_escalated":
        heading = "A Picho support ticket has reached a resolution escalation level."
    else:
        heading = "Picho Support replied to your ticket."
    body = (
        f"{heading}\n\nTicket: {ticket_id}\nSubject: {subject}\n\n"
        f"Open Picho to view the conversation: {link}\n\n"
        "For privacy, this notification does not include ticket messages."
    )
    level = event["payload"].get("escalation_level")
    level_text = f"\nEscalation level: {level}" if level is not None else ""
    body = body.replace("\n\nOpen Picho", f"{level_text}\n\nOpen Picho")
    mail_subject = f"[Picho Support] {heading}"
    if event["recipient_kind"] == "support":
        recipient = os.getenv("PICHO_SUPPORT_EMAIL", "").strip()
        if not recipient:
            raise RuntimeError("support_notification_recipient_not_configured")
    else:
        recipient = str(event["recipient_email"])
    return recipient, mail_subject, body


def process_one() -> bool:
    event = claim_notification()
    if event is None:
        return False
    try:
        recipient, subject, body = _message(event)
        send_support_notification(recipient, subject, body)
    except Exception as exc:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_notification_outbox
                       SET status=CASE WHEN attempts >= %s THEN 'dead' ELSE 'pending' END,
                           available_at=NOW() + make_interval(
                               secs => LEAST(3600, (30 * power(2, LEAST(attempts, 10)))::int)),
                           locked_at=NULL,last_error=%s
                       WHERE id=%s""",
                    (MAX_ATTEMPTS, str(exc)[:1000], event["id"]),
                )
        return True
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_notification_outbox
                   SET status='sent',sent_at=NOW(),locked_at=NULL,last_error=NULL
                   WHERE id=%s""",
                (event["id"],),
            )
    return True


def delivery_configured() -> bool:
    """Leave events pending until all required mail-routing settings exist."""
    return all(os.getenv(key, "").strip() for key in (
        "PICHO_EMAIL_SMTP_HOST", "PICHO_EMAIL_FROM", "PICHO_SUPPORT_EMAIL"
    )) and os.getenv("PICHO_PUBLIC_BASE_URL", "").strip().startswith(("https://", "http://"))


def run_worker() -> None:
    while True:
        try:
            if not delivery_configured() or not process_one():
                time.sleep(POLL_SECONDS)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # A transient database outage must not terminate the long-running worker.
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    run_worker()
