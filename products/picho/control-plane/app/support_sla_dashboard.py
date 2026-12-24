"""Operator SLA monitoring views and audit-history queries (PH-10.3.4.4)."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from app.tickets import _connect, _ticket


DEFAULT_APPROACHING_MINUTES = 60


def sla_dashboard_summary(approaching_minutes: int = DEFAULT_APPROACHING_MINUTES) -> dict[str, int | float]:
    """Aggregate current SLA health and observed response/resolution compliance."""
    approaching = """(
        COALESCE((sla.first_responded_at IS NULL
          AND sla.first_response_due_at > NOW()
          AND sla.first_response_due_at <= NOW() + make_interval(mins => %s)), FALSE)
        OR
        COALESCE((sla.resolved_at IS NULL
          AND sla.resolution_due_at > NOW()
          AND sla.resolution_due_at <= NOW() + make_interval(mins => %s)), FALSE)
    )"""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""SELECT
                     COUNT(*) FILTER (
                       WHERE sla.state='active'
                         AND ticket.status NOT IN ('resolved','closed')
                     ) AS active,
                     COUNT(*) FILTER (WHERE sla.state='paused') AS paused,
                     COUNT(*) FILTER (
                       WHERE sla.response_breached_at IS NOT NULL
                          OR sla.resolution_breached_at IS NOT NULL
                          OR (sla.state='active' AND ticket.status NOT IN ('resolved','closed') AND (
                            COALESCE((sla.first_responded_at IS NULL
                              AND sla.first_response_due_at <= NOW()), FALSE)
                            OR COALESCE((sla.resolved_at IS NULL
                              AND sla.resolution_due_at <= NOW()), FALSE)
                          ))
                     ) AS breached,
                     COUNT(*) FILTER (
                       WHERE sla.state='active'
                         AND ticket.status NOT IN ('resolved','closed')
                         AND sla.response_breached_at IS NULL
                         AND sla.resolution_breached_at IS NULL
                         AND {approaching}
                     ) AS approaching,
                     COUNT(*) FILTER (
                       WHERE sla.state='active'
                         AND ticket.status NOT IN ('resolved','closed')
                         AND sla.response_breached_at IS NULL
                         AND sla.resolution_breached_at IS NULL
                         AND NOT {approaching}
                         AND NOT COALESCE((sla.first_responded_at IS NULL
                           AND sla.first_response_due_at <= NOW()), FALSE)
                         AND NOT COALESCE((sla.resolved_at IS NULL
                           AND sla.resolution_due_at <= NOW()), FALSE)
                     ) AS on_track,
                     COUNT(*) FILTER (
                       WHERE sla.state='completed' OR sla.resolved_at IS NOT NULL
                          OR ticket.status IN ('resolved','closed')
                     ) AS completed,
                     COUNT(*) FILTER (
                       WHERE sla.first_responded_at IS NOT NULL
                          OR sla.response_breached_at IS NOT NULL
                     ) AS response_samples,
                     COUNT(*) FILTER (
                       WHERE sla.first_responded_at IS NOT NULL
                         AND sla.response_breached_at IS NULL
                     ) AS response_met,
                     COUNT(*) FILTER (
                       WHERE sla.resolved_at IS NOT NULL
                          OR sla.resolution_breached_at IS NOT NULL
                     ) AS resolution_samples,
                     COUNT(*) FILTER (
                       WHERE sla.resolved_at IS NOT NULL
                         AND sla.resolution_breached_at IS NULL
                     ) AS resolution_met
                   FROM picho_support_ticket_sla AS sla
                   JOIN picho_support_tickets AS ticket ON ticket.id=sla.ticket_id""",
                (approaching_minutes, approaching_minutes,
                 approaching_minutes, approaching_minutes),
            )
            row = cursor.fetchone()
            cursor.execute(
                """SELECT COUNT(*) AS count
                   FROM picho_support_sla_audit_events
                   WHERE event_type IN ('response_breached','resolution_breached')
                     AND occurred_at >= NOW() - INTERVAL '24 hours'"""
            )
            breach_events_24h = int(cursor.fetchone()["count"])
    response_samples = int(row["response_samples"] or 0)
    resolution_samples = int(row["resolution_samples"] or 0)
    return {
        "active": int(row["active"] or 0),
        "paused": int(row["paused"] or 0),
        "breached": int(row["breached"] or 0),
        "approaching": int(row["approaching"] or 0),
        "on_track": int(row["on_track"] or 0),
        "completed": int(row["completed"] or 0),
        "response_samples": response_samples,
        "response_compliant": int(row["response_met"] or 0),
        "response_compliance_percent": round(
            100 * int(row["response_met"] or 0) / response_samples, 1
        ) if response_samples else 0.0,
        "resolution_samples": resolution_samples,
        "resolution_compliant": int(row["resolution_met"] or 0),
        "resolution_compliance_percent": round(
            100 * int(row["resolution_met"] or 0) / resolution_samples, 1
        ) if resolution_samples else 0.0,
        "breach_events_24h": breach_events_24h,
        "approaching_window_minutes": approaching_minutes,
    }


def list_sla_tickets(
    bucket: str = "all",
    limit: int = 50,
    offset: int = 0,
    approaching_minutes: int = DEFAULT_APPROACHING_MINUTES,
) -> list[dict[str, Any]]:
    """List ticket/SLA metadata without conversation bodies or customer emails."""
    approaching = """(
        COALESCE((sla.first_responded_at IS NULL
          AND sla.first_response_due_at > NOW()
          AND sla.first_response_due_at <= NOW() + make_interval(mins => %s)), FALSE)
        OR
        COALESCE((sla.resolved_at IS NULL
          AND sla.resolution_due_at > NOW()
          AND sla.resolution_due_at <= NOW() + make_interval(mins => %s)), FALSE)
    )"""
    overdue = """(
        COALESCE((sla.first_responded_at IS NULL
          AND sla.first_response_due_at <= NOW()), FALSE)
        OR
        COALESCE((sla.resolved_at IS NULL
          AND sla.resolution_due_at <= NOW()), FALSE)
    )"""
    predicates = {
        "breached": f"""(
            sla.response_breached_at IS NOT NULL OR sla.resolution_breached_at IS NOT NULL
            OR (sla.state='active' AND ticket.status NOT IN ('resolved','closed') AND {overdue})
        )""",
        "approaching": f"""(
            sla.state='active'
            AND ticket.status NOT IN ('resolved','closed')
            AND sla.response_breached_at IS NULL AND sla.resolution_breached_at IS NULL
            AND {approaching}
        )""",
        "on_track": f"""(
            sla.state='active'
            AND ticket.status NOT IN ('resolved','closed')
            AND sla.response_breached_at IS NULL AND sla.resolution_breached_at IS NULL
            AND NOT {approaching}
            AND NOT {overdue}
        )""",
        "completed": """(
            sla.state='completed' OR sla.resolved_at IS NOT NULL
            OR ticket.status IN ('resolved','closed')
        )""",
        "paused": "sla.state='paused'",
    }
    query = """SELECT sla.ticket_id,ticket.subject,ticket.priority,ticket.status AS ticket_status,
                      ticket.assigned_to,tenant.name AS tenant_name,tenant.slug AS tenant_slug,
                      sla.state AS sla_state,sla.first_response_due_at,sla.resolution_due_at,
                      sla.first_responded_at,sla.resolved_at,sla.response_breached_at,
                      sla.resolution_breached_at,
                      CASE
                        WHEN sla.response_breached_at IS NOT NULL
                          OR (sla.state='active' AND sla.first_responded_at IS NULL AND sla.first_response_due_at <= NOW())
                          THEN 'breached'
                        WHEN sla.state='paused' THEN 'paused'
                        WHEN sla.first_responded_at IS NOT NULL THEN 'met'
                        WHEN sla.first_response_due_at IS NULL THEN 'not_scheduled'
                        WHEN sla.first_response_due_at <= NOW() + make_interval(mins => %s)
                          THEN 'approaching'
                        ELSE 'on_track'
                      END AS response_health,
                      CASE
                        WHEN sla.resolution_breached_at IS NOT NULL
                          OR (sla.state='active' AND sla.resolved_at IS NULL AND sla.resolution_due_at <= NOW())
                          THEN 'breached'
                        WHEN sla.state='paused' THEN 'paused'
                        WHEN sla.resolved_at IS NOT NULL THEN 'met'
                        WHEN sla.resolution_due_at IS NULL THEN 'not_scheduled'
                        WHEN sla.resolution_due_at <= NOW() + make_interval(mins => %s)
                          THEN 'approaching'
                        ELSE 'on_track'
                      END AS resolution_health
               FROM picho_support_ticket_sla AS sla
               JOIN picho_support_tickets AS ticket ON ticket.id=sla.ticket_id
               JOIN picho_tenants AS tenant ON tenant.id=ticket.tenant_id"""
    params: list[Any] = [approaching_minutes, approaching_minutes]
    if bucket in predicates:
        query += " WHERE " + predicates[bucket]
        if bucket in ("approaching", "on_track"):
            params.extend([approaching_minutes, approaching_minutes])
    query += """ ORDER BY
                 CASE WHEN sla.response_breached_at IS NOT NULL
                           OR sla.resolution_breached_at IS NOT NULL THEN 0 ELSE 1 END,
                 LEAST(COALESCE(sla.first_response_due_at,'infinity'::timestamptz),
                       COALESCE(sla.resolution_due_at,'infinity'::timestamptz)),
                 ticket.created_at DESC LIMIT %s OFFSET %s"""
    params.extend([limit, offset])
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, tuple(params))
            return [_ticket(row) for row in cursor.fetchall()]


def sla_ticket_audit(ticket_id: UUID, limit: int = 100) -> list[dict[str, Any]] | None:
    """Return audit history for one SLA ticket; no ticket conversation content."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT ticket_id FROM picho_support_ticket_sla WHERE ticket_id=%s",
                (ticket_id,),
            )
            if cursor.fetchone() is None:
                return None
            cursor.execute(
                """SELECT id,event_type,actor_role,actor_identifier,details,occurred_at
                   FROM picho_support_sla_audit_events
                   WHERE ticket_id=%s ORDER BY occurred_at DESC,id DESC LIMIT %s""",
                (ticket_id, limit),
            )
            return [_ticket(row) for row in cursor.fetchall()]
