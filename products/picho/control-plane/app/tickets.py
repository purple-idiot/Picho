"""Tenant-scoped customer support ticket persistence for Picho PH-10.3.1."""
from __future__ import annotations

import json
import os
from typing import Any
from uuid import UUID, uuid4

from app.support_sla_lifecycle import (
    initialize_ticket_sla, record_first_response, sync_ticket_sla,
)

import psycopg
from psycopg.rows import dict_row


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


def _ticket(row: dict[str, Any]) -> dict[str, Any]:
    return {key: (str(value) if isinstance(value, UUID) else value)
            for key, value in row.items()}


def create_ticket(tenant_id: str, email: str, subject: str, category: str,
                  priority: str, body: str) -> dict[str, Any]:
    ticket_id = uuid4()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO picho_support_tickets
                   (id, tenant_id, created_by_email, subject, category, priority)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   RETURNING id,tenant_id,created_by_email,subject,category,priority,
                             status,assigned_to,created_at,updated_at,last_activity_at""",
                (ticket_id, tenant_id, email, subject.strip(), category, priority),
            )
            ticket = _ticket(cursor.fetchone())
            # Policy selection, deadline calculation, ticket creation, initial reply and
            # notification outbox insertion commit or roll back as one unit.
            initialize_ticket_sla(
                cursor, ticket_id, tenant_id, priority, email
            )
            cursor.execute(
                """INSERT INTO picho_notification_outbox
                   (id,event_key,ticket_id,recipient_kind,event_type,payload)
                   VALUES (%s,%s,%s,'support','ticket_created',%s::jsonb)""",
                (uuid4(), f"ticket-created:{ticket_id}", ticket_id,
                 json.dumps({"subject": ticket["subject"]})),
            )
            cursor.execute(
                """INSERT INTO picho_support_ticket_replies
                   (id,ticket_id,author_email,author_role,body)
                   VALUES (%s,%s,%s,'customer',%s)""",
                (uuid4(), ticket_id, email, body.strip()),
            )
    return ticket

def list_customer_tickets(tenant_id: str) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,tenant_id,created_by_email,subject,category,priority,status,
                          assigned_to,created_at,updated_at,last_activity_at
                   FROM picho_support_tickets
                   WHERE tenant_id=%s ORDER BY last_activity_at DESC LIMIT 200""",
                (tenant_id,),
            )
            return [_ticket(row) for row in cursor.fetchall()]


def list_admin_tickets(status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    query = """SELECT st.id,st.tenant_id,st.created_by_email,st.subject,st.category,
                      st.priority,st.status,st.assigned_to,st.created_at,st.updated_at,
                      st.last_activity_at,t.name AS tenant_name,t.slug AS tenant_slug
               FROM picho_support_tickets st
               JOIN picho_tenants t ON t.id=st.tenant_id"""
    params: tuple[Any, ...]
    if status:
        query += " WHERE st.status=%s"
        params = (status, limit)
    else:
        params = (limit,)
    query += " ORDER BY st.last_activity_at DESC LIMIT %s"
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return [_ticket(row) for row in cursor.fetchall()]


def get_ticket(ticket_id: UUID, tenant_id: str | None = None,
               include_internal: bool = False) -> dict[str, Any] | None:
    query = """SELECT st.id,st.tenant_id,st.created_by_email,st.subject,st.category,
                      st.priority,st.status,st.assigned_to,st.created_at,st.updated_at,
                      st.last_activity_at,t.name AS tenant_name,t.slug AS tenant_slug
               FROM picho_support_tickets st JOIN picho_tenants t ON t.id=st.tenant_id
               WHERE st.id=%s"""
    params: tuple[Any, ...] = (ticket_id,)
    if tenant_id is not None:
        query += " AND st.tenant_id=%s"
        params = (ticket_id, tenant_id)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            row = cursor.fetchone()
            if row is None:
                return None
            ticket = _ticket(row)
            reply_query = """SELECT id,author_email,author_role,body,internal_note,created_at
                             FROM picho_support_ticket_replies WHERE ticket_id=%s"""
            if not include_internal:
                reply_query += " AND internal_note=FALSE"
            reply_query += " ORDER BY created_at ASC"
            cursor.execute(reply_query, (ticket_id,))
            ticket["replies"] = [_ticket(reply) for reply in cursor.fetchall()]
            return ticket


def add_ticket_reply(ticket_id: UUID, tenant_id: str | None, email: str,
                     role: str, body: str, internal_note: bool = False) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            query = """SELECT id,status,created_by_email,subject,tenant_id,priority
                       FROM picho_support_tickets WHERE id=%s"""
            params: tuple[Any, ...] = (ticket_id,)
            if tenant_id is not None:
                query += " AND tenant_id=%s"
                params = (ticket_id, tenant_id)
            cursor.execute(query + " FOR UPDATE", params)
            ticket = cursor.fetchone()
            if ticket is None:
                return None
            if ticket["status"] in ("resolved", "closed"):
                raise ValueError("ticket_is_closed")
            cursor.execute(
                """INSERT INTO picho_support_ticket_replies
                   (id,ticket_id,author_email,author_role,body,internal_note)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id,author_email,author_role,
                             body,internal_note,created_at""",
                (uuid4(), ticket_id, email, role, body.strip(), internal_note),
            )
            reply = _ticket(cursor.fetchone())
            if role == "customer":
                recipient_kind, recipient_email, event_type = "support", None, "customer_replied"
            elif not internal_note:
                recipient_kind, recipient_email, event_type = "customer", ticket["created_by_email"], "operator_replied"
            else:
                recipient_kind = recipient_email = event_type = None
            if recipient_kind is not None:
                cursor.execute(
                    """INSERT INTO picho_notification_outbox
                       (id,event_key,ticket_id,recipient_kind,recipient_email,event_type,payload)
                       VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                    (uuid4(), f"ticket-reply:{reply['id']}", ticket_id,
                     recipient_kind, recipient_email, event_type,
                     json.dumps({"subject": ticket["subject"]})),
                )
            next_status = "waiting_customer" if role == "operator" and not internal_note else (
                "open" if role == "customer" else ticket["status"])
            cursor.execute(
                """UPDATE picho_support_tickets SET status=%s,updated_at=NOW(),
                          last_activity_at=NOW() WHERE id=%s""",
                (next_status, ticket_id),
            )
            if role == "operator" and not internal_note:
                record_first_response(cursor, ticket_id, email)
            if next_status != ticket["status"]:
                sync_ticket_sla(
                    cursor, ticket_id, ticket["tenant_id"], ticket["status"],
                    next_status, ticket["priority"], ticket["priority"],
                    role, email,
                )
            return reply

def update_ticket(ticket_id: UUID, status: str | None = None,
                  priority: str | None = None, assigned_to: str | None = None,
                  set_assigned_to: bool = False,
                  actor_role: str = "operator",
                  actor_identifier: str | None = None) -> dict[str, Any] | None:
    fields = []
    values: list[Any] = []
    if status is not None:
        fields.append("status=%s")
        values.append(status)
    if priority is not None:
        fields.append("priority=%s")
        values.append(priority)
    if set_assigned_to:
        fields.append("assigned_to=%s")
        values.append(assigned_to.strip().lower() if assigned_to else None)
    if not fields:
        return get_ticket(ticket_id, include_internal=True)
    fields.extend(["updated_at=NOW()", "last_activity_at=NOW()"])
    values.append(ticket_id)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT tenant_id,status,priority FROM picho_support_tickets
                   WHERE id=%s FOR UPDATE""", (ticket_id,)
            )
            previous = cursor.fetchone()
            if previous is None:
                return None
            cursor.execute(
                """UPDATE picho_support_tickets SET """ + ", ".join(fields) +
                """ WHERE id=%s
                   RETURNING id,tenant_id,created_by_email,subject,category,priority,
                             status,assigned_to,created_at,updated_at,last_activity_at""",
                values,
            )
            row = cursor.fetchone()
            if row is None:
                return None
            sync_ticket_sla(
                cursor, ticket_id, previous["tenant_id"], previous["status"],
                row["status"], previous["priority"], row["priority"],
                actor_role, actor_identifier,
            )
            return _ticket(row)
