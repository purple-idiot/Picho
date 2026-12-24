"""Transactional ticket/SLA lifecycle integration for PH-10.3.4.5."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.support_sla import add_business_minutes, business_seconds_between


def _audit(cursor, ticket_id, event_type: str, actor_role: str,
           actor_identifier: str | None, details: dict[str, Any] | None = None) -> None:
    from psycopg.types.json import Jsonb
    cursor.execute(
        """INSERT INTO picho_support_sla_audit_events
           (id,ticket_id,event_type,actor_role,actor_identifier,details)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (uuid4(), ticket_id, event_type, actor_role, actor_identifier, Jsonb(details or {})),
    )


def _now(cursor) -> datetime:
    cursor.execute("SELECT NOW() AS now")
    return cursor.fetchone()["now"]


def _calendar(cursor, tenant_id, calendar_id):
    if calendar_id is None:
        cursor.execute(
            """SELECT id FROM picho_support_business_calendars
               WHERE enabled=TRUE AND is_default=TRUE
                 AND (tenant_id=%s OR tenant_id IS NULL)
               ORDER BY (tenant_id IS NOT NULL) DESC LIMIT 1""",
            (tenant_id,),
        )
        row = cursor.fetchone()
        calendar_id = row["id"] if row else None
    if calendar_id is None:
        raise ValueError("sla_business_calendar_not_configured")
    cursor.execute(
        """SELECT id,timezone FROM picho_support_business_calendars
           WHERE id=%s AND enabled=TRUE AND (tenant_id=%s OR tenant_id IS NULL)""",
        (calendar_id, tenant_id),
    )
    calendar = cursor.fetchone()
    if calendar is None:
        raise ValueError("sla_business_calendar_not_found_or_not_accessible")
    cursor.execute(
        """SELECT weekday,opens_at,closes_at FROM picho_support_business_hours
           WHERE calendar_id=%s ORDER BY weekday,opens_at""", (calendar_id,)
    )
    schedule: dict[int, list[tuple]] = {}
    for row in cursor.fetchall():
        schedule.setdefault(row["weekday"], []).append((row["opens_at"], row["closes_at"]))
    cursor.execute(
        "SELECT holiday_date FROM picho_support_business_holidays WHERE calendar_id=%s",
        (calendar_id,),
    )
    holidays = {row["holiday_date"] for row in cursor.fetchall()}
    return calendar_id, calendar["timezone"], schedule, holidays


def _policy(cursor, tenant_id, priority):
    cursor.execute(
        """SELECT id,tenant_id,response_target_minutes,resolution_target_minutes,
                  business_calendar_id
           FROM picho_support_sla_policies
           WHERE priority=%s AND enabled=TRUE
             AND (tenant_id=%s OR tenant_id IS NULL)
           ORDER BY (tenant_id IS NOT NULL) DESC LIMIT 1""",
        (priority, tenant_id),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError("sla_policy_not_configured_for_priority")
    return row


def _deadlines(cursor, tenant_id, policy, start_at, include_response=True):
    calendar_id, timezone_name, schedule, holidays = _calendar(
        cursor, tenant_id, policy["business_calendar_id"]
    )
    result = {"business_calendar_id": calendar_id}
    if include_response:
        result["first_response_due_at"] = add_business_minutes(
            start_at, policy["response_target_minutes"], timezone_name, schedule, holidays
        )
    result["resolution_due_at"] = add_business_minutes(
        start_at, policy["resolution_target_minutes"], timezone_name, schedule, holidays
    )
    return result


def initialize_ticket_sla(cursor, ticket_id, tenant_id, priority, actor_identifier):
    """Create the immutable target snapshot and audit records in the ticket transaction."""
    policy = _policy(cursor, tenant_id, priority)
    started_at = _now(cursor)
    deadlines = _deadlines(cursor, tenant_id, policy, started_at)
    cursor.execute(
        """INSERT INTO picho_support_ticket_sla
           (ticket_id,policy_id,priority,response_target_minutes,resolution_target_minutes,
            started_at,first_response_due_at,resolution_due_at,business_calendar_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (ticket_id, policy["id"], priority, policy["response_target_minutes"],
         policy["resolution_target_minutes"], started_at,
         deadlines["first_response_due_at"], deadlines["resolution_due_at"],
         deadlines["business_calendar_id"]),
    )
    _audit(cursor, ticket_id, "policy_assigned", "system", actor_identifier,
           {"policy_id": str(policy["id"]), "priority": priority})
    _audit(cursor, ticket_id, "deadlines_calculated", "system", actor_identifier,
           {key: value.isoformat() for key, value in deadlines.items()
            if key != "business_calendar_id"})


def record_first_response(cursor, ticket_id, actor_identifier):
    """Record the first public operator response exactly once."""
    now = _now(cursor)
    cursor.execute(
        """UPDATE picho_support_ticket_sla
           SET first_responded_at=%s,updated_at=%s
           WHERE ticket_id=%s AND first_responded_at IS NULL""",
        (now, now, ticket_id),
    )
    if cursor.rowcount:
        _audit(cursor, ticket_id, "response_met", "operator", actor_identifier,
               {"first_responded_at": now.isoformat()})


def sync_ticket_sla(cursor, ticket_id, tenant_id, old_status, new_status,
                    old_priority, new_priority, actor_role, actor_identifier):
    """Synchronize status/priority transitions with the ticket's SLA row."""
    cursor.execute(
        "SELECT * FROM picho_support_ticket_sla WHERE ticket_id=%s FOR UPDATE",
        (ticket_id,),
    )
    sla = cursor.fetchone()
    if sla is None:
        return

    now = _now(cursor)
    if old_priority != new_priority:
        policy = _policy(cursor, tenant_id, new_priority)
        deadline_start = sla["paused_at"] if sla["state"] == "paused" and sla["paused_at"] else now
        deadlines = _deadlines(
            cursor, tenant_id, policy, deadline_start,
            include_response=sla["first_responded_at"] is None,
        )
        cursor.execute(
            """UPDATE picho_support_ticket_sla
               SET policy_id=%s,priority=%s,response_target_minutes=%s,
                   resolution_target_minutes=%s,business_calendar_id=%s,
                   first_response_due_at=CASE WHEN first_responded_at IS NULL
                     THEN %s ELSE first_response_due_at END,
                   resolution_due_at=%s,updated_at=%s
               WHERE ticket_id=%s""",
            (policy["id"], new_priority, policy["response_target_minutes"],
             policy["resolution_target_minutes"], deadlines["business_calendar_id"],
             deadlines.get("first_response_due_at"), deadlines["resolution_due_at"], now, ticket_id),
        )
        _audit(cursor, ticket_id, "priority_changed", actor_role, actor_identifier,
               {"from": old_priority, "to": new_priority})
        if sla["policy_id"] != policy["id"]:
            _audit(cursor, ticket_id, "policy_changed", actor_role, actor_identifier,
                   {"policy_id": str(policy["id"])})
        _audit(cursor, ticket_id, "deadlines_calculated", "system", actor_identifier,
               {key: value.isoformat() for key, value in deadlines.items()
                if key != "business_calendar_id"})

    if new_status in ("resolved", "closed") and old_status not in ("resolved", "closed"):
        cursor.execute(
            """UPDATE picho_support_ticket_sla
               SET state='completed',paused_at=NULL,resolved_at=%s,updated_at=%s
               WHERE ticket_id=%s""", (now, now, ticket_id)
        )
        _audit(cursor, ticket_id, "ticket_resolved", actor_role, actor_identifier,
               {"status": new_status, "resolved_at": now.isoformat()})
        return

    if old_status in ("resolved", "closed") and new_status not in ("resolved", "closed"):
        policy = _policy(cursor, tenant_id, new_priority)
        deadlines = _deadlines(
            cursor, tenant_id, policy, now,
            include_response=sla["first_responded_at"] is None,
        )
        cursor.execute(
            """UPDATE picho_support_ticket_sla SET state='active',paused_at=NULL,
               resolved_at=NULL,policy_id=%s,priority=%s,
               response_target_minutes=%s,resolution_target_minutes=%s,
               business_calendar_id=%s,
               first_response_due_at=CASE WHEN first_responded_at IS NULL
                 THEN %s ELSE first_response_due_at END,
               resolution_due_at=%s,updated_at=%s WHERE ticket_id=%s""",
            (policy["id"], new_priority, policy["response_target_minutes"],
             policy["resolution_target_minutes"], deadlines["business_calendar_id"],
             deadlines.get("first_response_due_at"), deadlines["resolution_due_at"], now, ticket_id),
        )
        _audit(cursor, ticket_id, "ticket_reopened", actor_role, actor_identifier,
               {"status": new_status})
        _audit(cursor, ticket_id, "deadlines_calculated", "system", actor_identifier,
               {key: value.isoformat() for key, value in deadlines.items()
                if key != "business_calendar_id"})
        return

    if new_status == "waiting_customer" and old_status != "waiting_customer":
        cursor.execute(
            """UPDATE picho_support_ticket_sla SET state='paused',paused_at=%s,updated_at=%s
               WHERE ticket_id=%s AND state='active'""", (now, now, ticket_id)
        )
        if cursor.rowcount:
            _audit(cursor, ticket_id, "paused", actor_role, actor_identifier,
                   {"paused_at": now.isoformat()})
    elif old_status == "waiting_customer" and new_status != "waiting_customer":
        cursor.execute(
            """SELECT paused_at FROM picho_support_ticket_sla
               WHERE ticket_id=%s AND state='paused'""", (ticket_id,)
        )
        paused = cursor.fetchone()
        if paused and paused["paused_at"]:
            _, timezone_name, schedule, holidays = _calendar(
                cursor, tenant_id, sla.get("business_calendar_id")
            )
            seconds = business_seconds_between(
                paused["paused_at"], now, timezone_name, schedule, holidays
            )
            cursor.execute(
                """UPDATE picho_support_ticket_sla
                   SET state='active',paused_at=NULL,
                       first_response_due_at=CASE WHEN first_responded_at IS NULL
                         THEN first_response_due_at + (%s * INTERVAL '1 second')
                         ELSE first_response_due_at END,
                       resolution_due_at=resolution_due_at + (%s * INTERVAL '1 second'),
                       accumulated_pause_seconds=accumulated_pause_seconds+%s,
                       updated_at=%s WHERE ticket_id=%s""",
                (seconds, seconds, seconds, now, ticket_id),
            )
            _audit(cursor, ticket_id, "resumed", actor_role, actor_identifier,
                   {"paused_seconds": seconds, "resumed_at": now.isoformat()})
