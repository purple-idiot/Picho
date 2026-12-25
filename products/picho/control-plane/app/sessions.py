"""Persistent server-side authentication session lifecycle for PH-12."""
from __future__ import annotations

import hashlib
import hmac
import os
import uuid
from typing import Any

import psycopg
from fastapi import HTTPException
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


def _session_hash(session_id: str) -> str:
    secret = os.getenv("PICHO_AUTH_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError("authentication_secret_not_configured")
    try:
        canonical_id = str(uuid.UUID(session_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("invalid_session_id") from exc
    return hmac.new(secret, canonical_id.encode("ascii"), hashlib.sha256).hexdigest()


def create_session(
    identity: dict[str, Any], ttl_seconds: int, user_agent: str | None = None
) -> str:
    """Persist a new session and return its opaque UUID identifier."""
    if ttl_seconds < 1 or ttl_seconds > 3600:
        raise ValueError("invalid_session_lifetime")
    session_id = str(uuid.uuid4())
    digest = _session_hash(session_id)
    safe_user_agent = str(user_agent or "").strip()[:512] or None
    role = identity.get("role")
    tenant_id = identity.get("tenant_id")
    if role not in {"operator", "customer"}:
        raise ValueError("invalid_session_role")
    if (role == "customer" and not tenant_id) or (role == "operator" and tenant_id is not None):
        raise ValueError("invalid_session_tenant")
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO picho_auth_sessions
                        (session_id, session_hash, subject, role, tenant_id, user_agent, expires_at)
                    VALUES (%s, %s, %s, %s, %s, %s, NOW() + (%s * INTERVAL '1 second'))""",
                    (session_id, digest, identity["sub"], role, tenant_id, safe_user_agent, ttl_seconds),
                )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="session_store_unavailable") from exc
    return session_id


def validate_session(session_id: str, identity: dict[str, Any]) -> None:
    """Reject missing, expired, revoked or identity-mismatched sessions; fail closed."""
    try:
        digest = _session_hash(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="session_invalid_or_revoked",
                            headers={"WWW-Authenticate": "Bearer"}) from exc
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_auth_sessions AS s
                       SET last_seen_at = NOW()
                     WHERE s.session_hash = %s
                       AND s.subject = %s
                       AND s.role = %s
                       AND s.tenant_id IS NOT DISTINCT FROM %s::uuid
                       AND s.revoked_at IS NULL
                       AND s.expires_at > NOW()
                       AND (
                           s.role <> 'customer'
                           OR EXISTS (
                               SELECT 1
                                 FROM picho_customers c
                                 JOIN picho_tenant_memberships m ON m.customer_id = c.id
                                WHERE LOWER(c.email) = LOWER(s.subject)
                                  AND m.tenant_id = s.tenant_id
                                  AND c.account_status = 'active'
                           )
                       )
                    RETURNING s.session_hash""",
                    (digest, identity.get("sub"), identity.get("role"), identity.get("tenant_id")),
                )
                valid = cursor.fetchone() is not None
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="session_store_unavailable") from exc
    if not valid:
        raise HTTPException(
            status_code=401,
            detail="session_invalid_or_revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )


def revoke_session(session_id: str, identity: dict[str, Any], reason: str = "logout") -> bool:
    """Revoke only the session belonging to the authenticated identity."""
    digest = _session_hash(session_id)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_auth_sessions
                       SET revoked_at = NOW(), revoke_reason = %s
                     WHERE session_hash = %s
                       AND subject = %s
                       AND role = %s
                       AND tenant_id IS NOT DISTINCT FROM %s::uuid
                       AND revoked_at IS NULL
                    RETURNING session_hash""",
                    (reason, digest, identity.get("sub"), identity.get("role"), identity.get("tenant_id")),
                )
                return cursor.fetchone() is not None
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="session_store_unavailable") from exc


def revoke_all_sessions(identity: dict[str, Any], reason: str = "logout_all") -> int:
    """Revoke every active session for exactly one identity and tenant scope."""
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_auth_sessions
                       SET revoked_at = NOW(), revoke_reason = %s
                     WHERE subject = %s
                       AND role = %s
                       AND tenant_id IS NOT DISTINCT FROM %s::uuid
                       AND revoked_at IS NULL
                       AND expires_at > NOW()
                    RETURNING session_hash""",
                    (reason, identity.get("sub"), identity.get("role"), identity.get("tenant_id")),
                )
                return len(cursor.fetchall())
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="session_store_unavailable") from exc


def list_sessions(identity: dict[str, Any], current_session_id: str | None = None) -> list[dict[str, Any]]:
    """List active sessions in the current tenant scope without exposing session hashes."""
    role = identity.get("role")
    subject = identity.get("sub")
    tenant_id = identity.get("tenant_id")
    if role not in {"operator", "customer"} or not subject:
        raise HTTPException(status_code=403, detail="session_identity_invalid")
    try:
        current_digest = _session_hash(current_session_id) if current_session_id else None
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT session_id::text AS session_id,session_hash,user_agent,
                              created_at,last_seen_at,expires_at
                         FROM picho_auth_sessions
                        WHERE subject=%s AND role=%s
                          AND tenant_id IS NOT DISTINCT FROM %s::uuid
                          AND revoked_at IS NULL AND expires_at>NOW()
                        ORDER BY last_seen_at DESC
                        LIMIT 50""",
                    (subject, role, tenant_id),
                )
                rows = cursor.fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            is_current = bool(
                current_digest
                and hmac.compare_digest(str(row["session_hash"]).strip(), current_digest)
            )
            result.append({
                "session_id": row["session_id"],
                "created_at": row["created_at"],
                "last_seen_at": row["last_seen_at"],
                "expires_at": row["expires_at"],
                "user_agent": row["user_agent"],
                "is_current": is_current,
                "can_revoke": row["session_id"] is not None and not is_current,
                "legacy": row["session_id"] is None,
            })
        return result
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="session_store_unavailable") from exc
