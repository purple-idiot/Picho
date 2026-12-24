""""PH-MAIL-06 provisioning-queue monitoring and durable operator alert delivery."""
from __future__ import annotations

import os
import time
from typing import Any, Optional
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from app.email_delivery import send_support_notification

POLL_SECONDS = 15
MAX_ATTEMPTS = 8


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=5,
        row_factory=dict_row,
    )


def build_conditions(snapshot: dict[str, Any], pending_threshold: int = 50,
                     oldest_pending_seconds: int = 300) -> list[dict[str, str]]:
    """Return deterministic, content-free provisioning queue alert conditions."""
    conditions: list[dict[str, str]] = []
    dead = int(snapshot.get("dead_jobs", 0))
    pending = int(snapshot.get("pending_jobs", 0))
    stale = int(snapshot.get("stale_processing_jobs", 0))
    oldest = int(snapshot.get("oldest_pending_seconds") or 0)

    if dead:
        conditions.append({
            "alert_key": "mail-provisioning:dead-letter",
            "severity": "critical",
            "title": "Picho Mail provisioning dead-letter jobs",
            "details": f"{dead} provisioning job(s) are dead and require operator investigation.",
        })
    if pending >= pending_threshold or oldest >= oldest_pending_seconds:
        conditions.append({
            "alert_key": "mail-provisioning:pending-backlog",
            "severity": "warning" if pending < pending_threshold * 2 else "critical",
            "title": "Picho Mail provisioning backlog",
            "details": (
                f"{pending} ready job(s) are pending; the oldest ready job is "
                f"{oldest} second(s) old. Review worker health and adapter connectivity."
            ),
        })
    if stale:
        conditions.append({
            "alert_key": "mail-provisioning:stale-processing",
            "severity": "critical",
            "title": "Picho Mail provisioning jobs have expired leases",
            "details": f"{stale} provisioning job(s) are processing beyond their lease expiry.",
        })
    return conditions


def queue_snapshot() -> dict[str, Any]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT
                     COUNT(*) FILTER (WHERE status='pending' AND available_at<=NOW()) AS pending_jobs,
                     COUNT(*) FILTER (WHERE status='dead') AS dead_jobs,
                     COUNT(*) FILTER (WHERE status='processing' AND lease_expires_at<NOW()) AS stale_processing_jobs,
                     COALESCE(EXTRACT(EPOCH FROM
                       NOW()-MIN(created_at) FILTER (WHERE status='pending' AND available_at<=NOW())),0)
                       AS oldest_pending_seconds
                   FROM picho_mail_provisioning_jobs"""
            )
            row = cursor.fetchone() or {}
            return {
                "pending_jobs": int(row.get("pending_jobs") or 0),
                "dead_jobs": int(row.get("dead_jobs") or 0),
                "stale_processing_jobs": int(row.get("stale_processing_jobs") or 0),
                "oldest_pending_seconds": int(row.get("oldest_pending_seconds") or 0),
            }


def sync_alerts(conditions: list[dict[str, str]]) -> int:
    """Open/reopen current conditions and resolve conditions no longer present."""
    keys = [item["alert_key"] for item in conditions]
    changed = 0
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_mail_ops_alerts
                   SET status='resolved',resolved_at=NOW(),acknowledged_by=NULL,
                       acknowledged_at=NULL,
                       notification_status=CASE WHEN notification_status IN ('pending','processing') THEN 'cancelled' ELSE notification_status END,
                       notification_locked_at=NULL,updated_at=NOW()
                   WHERE starts_with(alert_key,%s)
                     AND status IN ('open','acknowledged')
                     AND NOT (alert_key=ANY(%s))""",
                ("mail-provisioning:", keys),
            )
            changed += cursor.rowcount
            for item in conditions:
                cursor.execute(
                    """INSERT INTO picho_mail_ops_alerts
                       (id,alert_key,severity,title,details)
                       VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (alert_key) DO UPDATE SET
                         severity=EXCLUDED.severity,title=EXCLUDED.title,
                         details=EXCLUDED.details,last_seen_at=NOW(),
                         occurrence_count=picho_mail_ops_alerts.occurrence_count+1,
                         status=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                      THEN 'open' ELSE picho_mail_ops_alerts.status END,
                         resolved_at=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                          THEN NULL ELSE picho_mail_ops_alerts.resolved_at END,
                         acknowledged_by=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                              THEN NULL ELSE picho_mail_ops_alerts.acknowledged_by END,
                         acknowledged_at=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                              THEN NULL ELSE picho_mail_ops_alerts.acknowledged_at END,
                         notification_status=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                                  THEN 'pending' ELSE picho_mail_ops_alerts.notification_status END,
                         notification_attempts=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                                    THEN 0 ELSE picho_mail_ops_alerts.notification_attempts END,
                         notification_locked_at=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                                     THEN NULL ELSE picho_mail_ops_alerts.notification_locked_at END,
                         notification_available_at=CASE WHEN picho_mail_ops_alerts.status='resolved'
                                                        THEN NOW() ELSE picho_mail_ops_alerts.notification_available_at END,
                         updated_at=NOW()""",
                    (uuid4(), item["alert_key"], item["severity"], item["title"], item["details"]),
                )
                changed += 1
    return changed


def monitor_once() -> int:
    pending_threshold = max(1, int(os.getenv("PICHO_MAIL_ALERT_PENDING_THRESHOLD", "50")))
    oldest_threshold = max(1, int(os.getenv("PICHO_MAIL_ALERT_OLDEST_PENDING_SECONDS", "300")))
    conditions = build_conditions(queue_snapshot(), pending_threshold, oldest_threshold)
    return sync_alerts(conditions)


def claim_alert() -> Optional[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """WITH candidate AS (
                     SELECT id FROM picho_mail_ops_alerts
                     WHERE ((notification_status='pending' AND notification_available_at<=NOW())
                        OR (notification_status='processing'
                            AND notification_locked_at<NOW()-INTERVAL '2 minutes'))
                     AND status<>'resolved'
                     ORDER BY created_at
                     FOR UPDATE SKIP LOCKED LIMIT 1
                   )
                   UPDATE picho_mail_ops_alerts AS alert
                   SET notification_status='processing',notification_locked_at=NOW(),
                       notification_attempts=notification_attempts+1,updated_at=NOW()
                   FROM candidate
                   WHERE alert.id=candidate.id
                   RETURNING alert.id,alert.title,alert.severity,alert.details,
                             alert.notification_attempts"""
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return {key: str(value) if key == "id" else value for key, value in row.items()}


def delivery_configured() -> bool:
    return all(os.getenv(key, "").strip() for key in (
        "PICHO_EMAIL_SMTP_HOST", "PICHO_EMAIL_FROM", "PICHO_SUPPORT_EMAIL"
    ))


def deliver_one() -> bool:
    if not delivery_configured():
        return False
    alert = claim_alert()
    if alert is None:
        return False
    recipient = os.getenv("PICHO_SUPPORT_EMAIL", "").strip()
    try:
        if not recipient:
            raise RuntimeError("mail_operations_recipient_not_configured")
        subject = f"[Picho Mail {alert['severity'].upper()}] {alert['title']}"
        body = (
            f"{alert['title']}\n\nSeverity: {alert['severity']}\n"
            f"Alert ID: {alert['id']}\n\n{alert['details']}\n\n"
            "This alert contains queue metadata only; no customer message content or credentials."
        )
        send_support_notification(recipient, subject, body)
    except Exception as exc:
        attempts = int(alert["notification_attempts"])
        delay = min(3600, 30 * (2 ** min(max(attempts - 1, 0), 7)))
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_mail_ops_alerts
                       SET notification_status=CASE WHEN notification_attempts>=%s
                                                    THEN 'dead' ELSE 'pending' END,
                           notification_available_at=NOW()+(%s*INTERVAL '1 second'),
                           notification_locked_at=NULL,last_error_code=%s,updated_at=NOW()
                       WHERE id=%s""",
                    (MAX_ATTEMPTS, delay, type(exc).__name__[:80], alert["id"]),
                )
        return True

    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_mail_ops_alerts
                   SET notification_status='sent',notification_locked_at=NULL,
                       last_error_code=NULL,updated_at=NOW() WHERE id=%s""",
                (alert["id"],),
            )
    return True


def run_worker() -> None:
    while True:
        try:
            monitor_once()
            if not deliver_one():
                time.sleep(POLL_SECONDS)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Keep the worker alive through transient database/SMTP outages.
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    run_worker()
