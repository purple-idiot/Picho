"""PH-12 customer account state transitions and security audit."""
from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row


VALID_STATES = {"active", "suspended", "closed"}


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


def set_customer_account_status(
    customer_id: str, target_status: str, actor: str, reason: str
) -> dict[str, Any]:
    """Change one customer's account state and revoke sessions atomically.

    Closed accounts are terminal. A suspended account may be reactivated, but
    reactivation never restores sessions that were revoked during suspension.
    """
    if target_status not in VALID_STATES:
        raise ValueError("invalid_customer_account_status")
    normalized_reason = reason.strip()
    if not actor.strip() or len(normalized_reason) < 3 or len(normalized_reason) > 500:
        raise ValueError("invalid_customer_account_reason")

    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id, email, account_status
                     FROM picho_customers
                    WHERE id = %s
                    FOR UPDATE""",
                (customer_id,),
            )
            customer = cursor.fetchone()
            if customer is None:
                return {"status": "not_found"}

            previous = customer["account_status"]
            if previous == target_status:
                return {
                    "status": "unchanged",
                    "customer_id": str(customer["id"]),
                    "previous_status": previous,
                    "account_status": previous,
                    "revoked_sessions": 0,
                }
            if previous == "closed" or (previous == "suspended" and target_status not in {"active", "closed"}):
                return {"status": "invalid_transition"}

            cursor.execute(
                """UPDATE picho_customers
                      SET account_status = %s,
                          suspended_at = CASE WHEN %s = 'suspended' THEN NOW()
                                              WHEN %s = 'active' THEN NULL
                                              ELSE suspended_at END,
                          closed_at = CASE WHEN %s = 'closed' THEN NOW() ELSE NULL END,
                          account_status_updated_at = NOW(),
                          account_status_updated_by = %s,
                          account_status_reason = %s
                    WHERE id = %s""",
                (target_status, target_status, target_status, target_status,
                 actor.strip(), normalized_reason, customer_id),
            )

            revoked_sessions = 0
            if target_status in {"suspended", "closed"}:
                cursor.execute(
                    """UPDATE picho_auth_sessions
                          SET revoked_at = NOW(), revoke_reason = %s
                        WHERE subject = %s
                          AND role = 'customer'
                          AND revoked_at IS NULL
                          AND expires_at > NOW()
                    RETURNING session_hash""",
                    (f"customer_account_{target_status}", customer["email"]),
                )
                revoked_sessions = len(cursor.fetchall())

            cursor.execute(
                """INSERT INTO picho_customer_account_audit
                    (id, customer_id, previous_status, new_status, actor, reason)
                 VALUES (%s, %s, %s, %s, %s, %s)""",
                (str(uuid4()), customer_id, previous, target_status, actor.strip(), normalized_reason),
            )

    return {
        "status": "updated",
        "customer_id": str(customer_id),
        "previous_status": previous,
        "account_status": target_status,
        "revoked_sessions": revoked_sessions,
    }
