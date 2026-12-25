"""Persistent tenant-scoped live support chat (PH-10.3.5.1)."""
from __future__ import annotations

import hashlib
import secrets
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row


def _connect():
    import os
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def _row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: str(value) if isinstance(value, UUID) else value
            for key, value in row.items()}


def create_or_get_customer_conversation(tenant_id: str, customer_email: str) -> dict[str, Any]:
    """Return the tenant's current conversation or create one atomically."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO picho_live_chat_conversations
                   (id,tenant_id,customer_email)
                   VALUES (%s,%s,%s)
                   ON CONFLICT (tenant_id) WHERE status <> 'closed'
                   DO UPDATE SET tenant_id=EXCLUDED.tenant_id
                   RETURNING id,tenant_id,customer_email,status,assigned_to,
                             created_at,updated_at,last_activity_at,closed_at""",
                (uuid4(), tenant_id, customer_email),
            )
            return _row(cursor.fetchone())


def get_live_chat_conversation(
    conversation_id: UUID, tenant_id: str | None = None, include_messages: bool = True
) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            query = """SELECT c.id,c.tenant_id,c.customer_email,c.status,c.assigned_to,
                              c.created_at,c.updated_at,c.last_activity_at,c.closed_at,
                              t.name AS tenant_name,t.slug AS tenant_slug
                       FROM picho_live_chat_conversations c
                       JOIN picho_tenants t ON t.id=c.tenant_id WHERE c.id=%s"""
            params: tuple[Any, ...] = (conversation_id,)
            if tenant_id is not None:
                query += " AND c.tenant_id=%s"
                params = (conversation_id, tenant_id)
            cursor.execute(query, params)
            row = cursor.fetchone()
            if row is None:
                return None
            result = _row(row)
            if include_messages:
                cursor.execute(
                    """SELECT id,sequence_id,author_email,author_role,body,created_at
                       FROM picho_live_chat_messages WHERE conversation_id=%s
                       ORDER BY sequence_id ASC LIMIT 200""",
                    (conversation_id,),
                )
                result["messages"] = [_row(item) for item in cursor.fetchall()]
            return result


def list_live_chat_conversations(
    status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    query = """SELECT c.id,c.tenant_id,c.customer_email,c.status,c.assigned_to,
                      c.created_at,c.updated_at,c.last_activity_at,c.closed_at,
                      t.name AS tenant_name,t.slug AS tenant_slug
               FROM picho_live_chat_conversations c
               JOIN picho_tenants t ON t.id=c.tenant_id"""
    params: tuple[Any, ...] = (limit,)
    if status is not None:
        query += " WHERE c.status=%s"
        params = (status, limit)
    query += " ORDER BY c.last_activity_at DESC LIMIT %s"
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return [_row(item) for item in cursor.fetchall()]


def issue_live_chat_socket_ticket(
    conversation_id: UUID, principal_email: str, principal_role: str,
    tenant_id: str | None = None,
) -> str | None:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM picho_live_chat_socket_tickets WHERE expires_at<=NOW() OR consumed_at IS NOT NULL"
            )
            if tenant_id is None:
                cursor.execute(
                    "SELECT id FROM picho_live_chat_conversations WHERE id=%s",
                    (conversation_id,),
                )
            else:
                cursor.execute(
                    "SELECT id FROM picho_live_chat_conversations WHERE id=%s AND tenant_id=%s",
                    (conversation_id, tenant_id),
                )
            if cursor.fetchone() is None:
                return None
            cursor.execute(
                """INSERT INTO picho_live_chat_socket_tickets
                   (token_hash,conversation_id,principal_email,principal_role,tenant_id,
                    expires_at)
                   VALUES (%s,%s,%s,%s,%s,NOW()+INTERVAL '90 seconds')""",
                (token_hash, conversation_id, principal_email, principal_role, tenant_id),
            )
    return token


def consume_live_chat_socket_ticket(token: str) -> dict[str, Any] | None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_live_chat_socket_tickets
                   SET consumed_at=NOW()
                   WHERE token_hash=%s AND consumed_at IS NULL AND expires_at>NOW()
                   RETURNING conversation_id,principal_email,principal_role,tenant_id""",
                (token_hash,),
            )
            row = cursor.fetchone()
            return _row(row) if row else None


def list_live_chat_messages_after(conversation_id: UUID, after_sequence: int) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,sequence_id,author_email,author_role,body,created_at
                   FROM picho_live_chat_messages
                   WHERE conversation_id=%s AND sequence_id>%s
                   ORDER BY sequence_id ASC LIMIT 100""",
                (conversation_id, after_sequence),
            )
            return [_row(item) for item in cursor.fetchall()]


def add_live_chat_message(
    conversation_id: UUID, principal_email: str, principal_role: str,
    body: str, tenant_id: str | None = None,
) -> dict[str, Any]:
    clean_body = body.strip()
    if not clean_body or len(clean_body) > 4000:
        raise ValueError("live_chat_message_length_invalid")
    with _connect() as connection:
        with connection.cursor() as cursor:
            query = """SELECT id,status,tenant_id FROM picho_live_chat_conversations
                       WHERE id=%s"""
            params: tuple[Any, ...] = (conversation_id,)
            if tenant_id is not None:
                query += " AND tenant_id=%s"
                params = (conversation_id, tenant_id)
            cursor.execute(query + " FOR UPDATE", params)
            conversation = cursor.fetchone()
            if conversation is None:
                raise ValueError("live_chat_conversation_not_found")
            if conversation["status"] == "closed":
                raise ValueError("live_chat_conversation_closed")
            cursor.execute(
                """INSERT INTO picho_live_chat_messages
                   (id,conversation_id,author_email,author_role,body)
                   VALUES (%s,%s,%s,%s,%s)
                   RETURNING id,sequence_id,author_email,author_role,body,created_at""",
                (uuid4(), conversation_id, principal_email, principal_role, clean_body),
            )
            message = _row(cursor.fetchone())
            next_status = "waiting_customer" if principal_role == "operator" else "active"
            cursor.execute(
                """UPDATE picho_live_chat_conversations
                   SET status=%s,updated_at=NOW(),last_activity_at=NOW()
                   WHERE id=%s""",
                (next_status, conversation_id),
            )
            return message


def update_live_chat_conversation(
    conversation_id: UUID, status: str | None = None,
    assigned_to: str | None = None, set_assigned_to: bool = False,
) -> dict[str, Any] | None:
    fields: list[str] = []
    values: list[Any] = []
    if status is not None:
        fields.append("status=%s")
        values.append(status)
        fields.append("closed_at=CASE WHEN %s='closed' THEN NOW() ELSE NULL END")
        values.append(status)
    if set_assigned_to:
        fields.append("assigned_to=%s")
        values.append(assigned_to.strip().lower() if assigned_to else None)
    if not fields:
        return get_live_chat_conversation(conversation_id, include_messages=False)
    fields.extend(["updated_at=NOW()", "last_activity_at=NOW()"])
    values.append(conversation_id)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE picho_live_chat_conversations SET """ + ",".join(fields) +
                """ WHERE id=%s
                    RETURNING id,tenant_id,customer_email,status,assigned_to,
                              created_at,updated_at,last_activity_at,closed_at""",
                values,
            )
            row = cursor.fetchone()
            return _row(row) if row else None
