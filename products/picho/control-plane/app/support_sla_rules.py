"""Operator-managed SLA warning and escalation rule administration (PH-10.3.4.7)."""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from app.tickets import _connect, _ticket


RULE_FIELDS = (
    "priority", "metric", "trigger_type", "threshold_business_minutes",
    "escalation_level", "enabled",
)


def _values(row: dict[str, Any]) -> dict[str, Any]:
    return _ticket({key: row[key] for key in ("id", *RULE_FIELDS, "created_at", "updated_at")})


def _snapshot(row: dict[str, Any] | None) -> dict[str, Any]:
    return {key: row[key] for key in RULE_FIELDS} if row else {}


def list_sla_rules() -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,priority,metric,trigger_type,threshold_business_minutes,
                          escalation_level,enabled,created_at,updated_at
                   FROM picho_support_sla_escalation_rules
                   ORDER BY priority,metric,trigger_type,threshold_business_minutes,escalation_level"""
            )
            return [_values(row) for row in cursor.fetchall()]


def save_sla_rule(
    priority: str,
    metric: str,
    trigger_type: str,
    threshold_business_minutes: int,
    escalation_level: int,
    enabled: bool,
    actor_identifier: str,
    rule_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Create or replace one rule and persist a before/after audit record atomically."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            previous = None
            if rule_id is not None:
                cursor.execute(
                    """SELECT id,priority,metric,trigger_type,threshold_business_minutes,
                              escalation_level,enabled,created_at,updated_at
                       FROM picho_support_sla_escalation_rules WHERE id=%s FOR UPDATE""",
                    (rule_id,),
                )
                previous = cursor.fetchone()
                if previous is None:
                    return None
                cursor.execute(
                    """UPDATE picho_support_sla_escalation_rules
                       SET priority=%s,metric=%s,trigger_type=%s,
                           threshold_business_minutes=%s,escalation_level=%s,
                           enabled=%s,updated_at=NOW()
                       WHERE id=%s
                       RETURNING id,priority,metric,trigger_type,threshold_business_minutes,
                                 escalation_level,enabled,created_at,updated_at""",
                    (priority, metric, trigger_type, threshold_business_minutes,
                     escalation_level, enabled, rule_id),
                )
                action = ("enabled" if enabled else "disabled") if bool(previous["enabled"]) != enabled else "updated"
            else:
                rule_id = uuid4()
                cursor.execute(
                    """INSERT INTO picho_support_sla_escalation_rules
                       (id,priority,metric,trigger_type,threshold_business_minutes,
                        escalation_level,enabled)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)
                       RETURNING id,priority,metric,trigger_type,threshold_business_minutes,
                                 escalation_level,enabled,created_at,updated_at""",
                    (rule_id, priority, metric, trigger_type, threshold_business_minutes,
                     escalation_level, enabled),
                )
                action = "created"
            saved = cursor.fetchone()
            current = _values(saved)
            cursor.execute(
                """INSERT INTO picho_support_sla_rule_audit_events
                   (id,rule_id,action,actor_identifier,previous_values,new_values)
                   VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb)""",
                (uuid4(), rule_id, action, actor_identifier,
                 json.dumps(_snapshot(previous)),
                 json.dumps(_snapshot(saved))),
            )
            return current


def list_sla_rule_audit(rule_id: UUID | None = None, limit: int = 100) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            if rule_id is None:
                cursor.execute(
                    """SELECT id,rule_id,action,actor_identifier,previous_values,new_values,occurred_at
                       FROM picho_support_sla_rule_audit_events
                       ORDER BY occurred_at DESC,id DESC LIMIT %s""",
                    (limit,),
                )
            else:
                cursor.execute(
                    """SELECT id,rule_id,action,actor_identifier,previous_values,new_values,occurred_at
                       FROM picho_support_sla_rule_audit_events
                       WHERE rule_id=%s ORDER BY occurred_at DESC,id DESC LIMIT %s""",
                    (rule_id, limit),
                )
            return [_ticket(row) for row in cursor.fetchall()]
