"""Business-calendar-aware SLA warnings, breach detection and tiered escalation."""
from __future__ import annotations

import os
import time
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.support_sla import business_seconds_between, load_business_calendar


POLL_SECONDS = 30
BATCH_SIZE = 100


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


def rule_is_due(trigger_type: str, threshold_business_minutes: int,
                remaining_business_seconds: int) -> bool:
    """Evaluate a rule against signed business seconds to its deadline."""
    if trigger_type == "before_deadline":
        return 0 < remaining_business_seconds <= threshold_business_minutes * 60
    if trigger_type == "after_breach":
        return remaining_business_seconds <= -(threshold_business_minutes * 60)
    raise ValueError("unsupported_sla_escalation_trigger")


def _enqueue(cursor, ticket_id, subject, metric, trigger_type, rule, deadline):
    if trigger_type == "before_deadline":
        event_type = f"sla_{metric}_warning"
        audit_type = f"{metric}_warning"
        key = f"sla-{metric}-warning:{ticket_id}:{rule['id']}"
    else:
        event_type = f"sla_{metric}_escalated"
        audit_type = f"{metric}_escalated"
        key = f"sla-{metric}-escalation:{ticket_id}:{rule['id']}"

    cursor.execute(
        """INSERT INTO picho_notification_outbox
           (id,event_key,ticket_id,recipient_kind,event_type,payload)
           VALUES (%s,%s,%s,'support',%s,%s)
           ON CONFLICT (event_key) DO NOTHING
           RETURNING id""",
        (uuid4(), key, ticket_id, event_type,
         Jsonb({"subject": subject, "deadline": deadline.isoformat(),
                "priority": rule["priority"], "metric": metric,
                "trigger": trigger_type,
                "threshold_business_minutes": rule["threshold_business_minutes"],
                "escalation_level": rule["escalation_level"]})),
    )
    if cursor.fetchone() is None:
        return False
    cursor.execute(
        """INSERT INTO picho_support_sla_audit_events
           (id,ticket_id,event_type,actor_role,actor_identifier,details)
           VALUES (%s,%s,%s,'system','sla-monitor',%s)""",
        (uuid4(), ticket_id, audit_type,
         Jsonb({"rule_id": str(rule["id"]), "priority": rule["priority"],
                "metric": metric, "trigger": trigger_type,
                "threshold_business_minutes": rule["threshold_business_minutes"],
                "escalation_level": rule["escalation_level"],
                "deadline": deadline.isoformat()})),
    )
    return True


def process_due_events(limit: int = BATCH_SIZE) -> int:
    """Atomically enqueue each configured warning/escalation and breach once."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit_must_be_between_1_and_1000")

    emitted = 0
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT sla.ticket_id,sla.priority,sla.business_calendar_id,
                          sla.first_response_due_at,sla.resolution_due_at,
                          sla.response_breached_at,sla.resolution_breached_at,
                          sla.first_responded_at,sla.resolved_at,
                          ticket.subject,ticket.tenant_id,NOW() AS checked_at
                   FROM picho_support_ticket_sla AS sla
                   JOIN picho_support_tickets AS ticket ON ticket.id=sla.ticket_id
                   WHERE sla.state='active'
                     AND ticket.status NOT IN ('resolved','closed')
                     AND sla.business_calendar_id IS NOT NULL
                   ORDER BY LEAST(
                       COALESCE(sla.first_response_due_at,'infinity'::timestamptz),
                       COALESCE(sla.resolution_due_at,'infinity'::timestamptz)
                   ),sla.ticket_id
                   LIMIT %s FOR UPDATE OF sla SKIP LOCKED""",
                (limit,),
            )
            tickets = cursor.fetchall()
            for row in tickets:
                calendar = load_business_calendar(UUID(str(row["business_calendar_id"])))
                common = (calendar["timezone"], calendar["weekly_hours"], calendar["holidays"])
                cursor.execute(
                    """SELECT id,priority,metric,trigger_type,threshold_business_minutes,
                              escalation_level
                       FROM picho_support_sla_escalation_rules
                       WHERE enabled=TRUE AND priority=%s
                       ORDER BY metric,trigger_type,threshold_business_minutes,escalation_level""",
                    (row["priority"],),
                )
                rules = cursor.fetchall()

                metrics = (
                    ("response", row["first_response_due_at"], row["first_responded_at"],
                     row["response_breached_at"], "response_breached",
                     "sla_response_breached", "sla-response-breached"),
                    ("resolution", row["resolution_due_at"], row["resolved_at"],
                     row["resolution_breached_at"], "resolution_breached",
                     "sla_resolution_breached", "sla-resolution-breached"),
                )
                for metric, deadline, completed_at, breached_at, audit_type, event_type, key_prefix in metrics:
                    if deadline is None or completed_at is not None:
                        continue
                    remaining = int(business_seconds_between(
                        row["checked_at"], deadline, *common
                    )) if deadline > row["checked_at"] else -int(
                        business_seconds_between(deadline, row["checked_at"], *common)
                    )

                    for rule in rules:
                        if rule["metric"] != metric:
                            continue
                        if rule_is_due(rule["trigger_type"],
                                       rule["threshold_business_minutes"], remaining):
                            emitted += int(_enqueue(
                                cursor, row["ticket_id"], row["subject"], metric,
                                rule["trigger_type"], rule, deadline
                            ))

                    if deadline <= row["checked_at"] and breached_at is None:
                        column = "response_breached_at" if metric == "response" else "resolution_breached_at"
                        cursor.execute(
                            f"""UPDATE picho_support_ticket_sla
                                SET {column}=NOW(),updated_at=NOW()
                                WHERE ticket_id=%s AND {column} IS NULL""",
                            (row["ticket_id"],),
                        )
                        if cursor.rowcount == 1:
                            cursor.execute(
                                """INSERT INTO picho_support_sla_audit_events
                                   (id,ticket_id,event_type,actor_role,actor_identifier,details)
                                   VALUES (%s,%s,%s,'system','sla-monitor',%s)""",
                                (uuid4(), row["ticket_id"], audit_type,
                                 Jsonb({"deadline": deadline.isoformat()})),
                            )
                            cursor.execute(
                                """INSERT INTO picho_notification_outbox
                                   (id,event_key,ticket_id,recipient_kind,event_type,payload)
                                   VALUES (%s,%s,%s,'support',%s,%s)
                                   ON CONFLICT (event_key) DO NOTHING
                                   RETURNING id""",
                                (uuid4(), f"{key_prefix}:{row['ticket_id']}",
                                 row["ticket_id"], event_type,
                                 Jsonb({"subject": row["subject"], "deadline": deadline.isoformat()})),
                            )
                            emitted += int(cursor.fetchone() is not None)
    return emitted


def process_due_breaches(limit: int = BATCH_SIZE) -> int:
    """Compatibility alias retained for existing monitor integrations."""
    return process_due_events(limit)


def run_worker() -> None:
    while True:
        try:
            process_due_events()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # A transient database outage must not terminate the worker.
            pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    run_worker()
