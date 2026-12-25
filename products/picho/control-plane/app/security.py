"""Persistent authentication rate limiting for PH-10."""
from __future__ import annotations

import hashlib
import hmac
import os
import time

import psycopg
from fastapi import HTTPException, Request


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
    )


def _key_hash(scope: str, identity: str) -> str:
    secret = os.getenv("PICHO_AUTH_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError("authentication_secret_not_configured")
    message = (scope + "\\0" + identity.strip().lower()).encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def consume_rate_limit(scope: str, identity: str, limit: int, window_seconds: int) -> tuple[int, object]:
    """Atomically increment a fixed-window counter and return count/reset timestamp."""
    key_hash = _key_hash(scope, identity)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO picho_auth_rate_limits
                    (scope, key_hash, window_started_at, attempts)
                VALUES (%s, %s, NOW(), 1)
                ON CONFLICT (scope, key_hash) DO UPDATE SET
                    window_started_at = CASE
                        WHEN picho_auth_rate_limits.window_started_at
                             <= NOW() - (%s * INTERVAL '1 second')
                        THEN NOW()
                        ELSE picho_auth_rate_limits.window_started_at
                    END,
                    attempts = CASE
                        WHEN picho_auth_rate_limits.window_started_at
                             <= NOW() - (%s * INTERVAL '1 second')
                        THEN 1
                        ELSE picho_auth_rate_limits.attempts + 1
                    END
                RETURNING attempts,
                    window_started_at + (%s * INTERVAL '1 second') AS reset_at
                """,
                (scope, key_hash, window_seconds, window_seconds, window_seconds),
            )
            attempts, reset_at = cursor.fetchone()
    return int(attempts), reset_at


def _client_ip(request: Request) -> str:
    # Do not trust X-Forwarded-For until trusted proxy ranges are explicitly configured.
    return request.client.host if request.client else "unknown"


def enforce_login_rate_limit(request: Request, email: str) -> None:
    ip = _client_ip(request)
    # Separate limits make rotating email addresses or client IPs less useful.
    checks = (
        ("login_ip", ip, 20, 900),
        ("login_email", email.strip().lower(), 10, 900),
        ("login_pair", ip + "|" + email.strip().lower(), 5, 900),
    )
    for scope, identity, limit, window in checks:
        attempts, reset_at = consume_rate_limit(scope, identity, limit, window)
        if attempts > limit:
            retry_after = max(1, int((reset_at.timestamp() - time.time()) + 0.999))
            raise HTTPException(
                status_code=429,
                detail="too_many_authentication_attempts",
                headers={"Retry-After": str(retry_after)},
            )


def enforce_registration_rate_limit(request: Request) -> None:
    attempts, reset_at = consume_rate_limit("registration_ip", _client_ip(request), 3, 3600)
    if attempts > 3:
        retry_after = max(1, int((reset_at.timestamp() - time.time()) + 0.999))
        raise HTTPException(
            status_code=429,
            detail="too_many_registration_attempts",
            headers={"Retry-After": str(retry_after)},
        )


def enforce_verification_resend_rate_limit(request: Request, email: str) -> None:
    """Limit verification resend abuse by client IP and normalized email."""
    checks = (
        ("verification_resend_ip", _client_ip(request), 5, 3600),
        ("verification_resend_email", email.strip().lower(), 3, 3600),
    )
    for scope, identity, limit, window in checks:
        attempts, reset_at = consume_rate_limit(scope, identity, limit, window)
        if attempts > limit:
            retry_after = max(1, int((reset_at.timestamp() - time.time()) + 0.999))
            raise HTTPException(
                status_code=429,
                detail="too_many_verification_resend_attempts",
                headers={"Retry-After": str(retry_after)},
            )


def enforce_password_reset_rate_limit(request: Request, email: str) -> None:
    """Limit reset-email abuse by IP, normalized address and IP/address pair."""
    normalized = email.strip().lower()
    ip = _client_ip(request)
    for scope, identity, limit, window in (
        ("password_reset_ip", ip, 5, 3600),
        ("password_reset_email", normalized, 3, 3600),
        ("password_reset_pair", ip + "|" + normalized, 3, 3600),
    ):
        attempts, reset_at = consume_rate_limit(scope, identity, limit, window)
        if attempts > limit:
            retry_after = max(1, int((reset_at.timestamp() - time.time()) + 0.999))
            raise HTTPException(status_code=429, detail="too_many_password_reset_attempts",
                                headers={"Retry-After": str(retry_after)})



def enforce_mfa_challenge_rate_limit(request: Request, identity: str) -> None:
    """Limit second-factor guesses by source IP and account identity."""
    checks = (
        ("mfa_challenge_ip", _client_ip(request), 20, 900),
        ("mfa_challenge_identity", identity.strip().lower(), 8, 900),
    )
    for scope, key, limit, window in checks:
        attempts, reset_at = consume_rate_limit(scope, key, limit, window)
        if attempts > limit:
            retry_after = max(1, int((reset_at.timestamp() - time.time()) + 0.999))
            raise HTTPException(
                status_code=429,
                detail="too_many_mfa_attempts",
                headers={"Retry-After": str(retry_after)},
            )
