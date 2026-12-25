"""TOTP multi-factor authentication and recovery-code lifecycle for PH-12."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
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


def _identity_key(identity: dict) -> tuple[str, str]:
    subject = str(identity.get("sub") or "").strip().lower()
    role = identity.get("role")
    if not subject or role not in {"operator", "customer"}:
        raise HTTPException(status_code=403, detail="mfa_identity_invalid")
    return role, subject


def _fernet() -> Fernet:
    secret = os.getenv("PICHO_MFA_ENCRYPTION_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="mfa_encryption_not_configured")
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"picho-mfa-encryption-v1",
        info=b"totp-secret-at-rest",
    ).derive(secret)
    return Fernet(base64.urlsafe_b64encode(key))


def _encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("ascii")).decode("ascii")


def _decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="mfa_secret_unavailable") from exc


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_code(secret: str, at: float | None = None) -> str:
    """Return the six-digit RFC 6238 TOTP value for deterministic tests and clients."""
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8), casefold=True)
    counter = int((time.time() if at is None else at) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def matching_totp_step(secret: str, supplied: str, at: float | None = None) -> int | None:
    code = str(supplied or "").strip()
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    now = time.time() if at is None else at
    current_step = int(now // 30)
    for step in (-1, 0, 1):
        candidate = current_step + step
        if hmac.compare_digest(totp_code(secret, candidate * 30), code):
            return candidate
    return None


def verify_totp(secret: str, supplied: str, at: float | None = None) -> bool:
    return matching_totp_step(secret, supplied, at) is not None


def _recovery_hash(code: str) -> str:
    secret = os.getenv("PICHO_AUTH_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="authentication_secret_not_configured")
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    normalized = "".join(ch for ch in str(code).upper() if ch in allowed)
    return hmac.new(secret, b"picho-mfa-recovery:" + normalized.encode("ascii"), hashlib.sha256).hexdigest()


def _audit(cursor, subject: str, role: str, event: str) -> None:
    cursor.execute(
        """INSERT INTO picho_auth_mfa_audit (id,subject,role,event)
           VALUES (%s,%s,%s,%s)""",
        (str(uuid4()), subject, role, event),
    )



def _challenge_hash(challenge_id: str) -> str:
    secret = os.getenv("PICHO_AUTH_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="authentication_secret_not_configured")
    try:
        canonical = str(UUID(challenge_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="mfa_challenge_invalid") from exc
    return hmac.new(secret, b"picho-mfa-challenge:" + canonical.encode("ascii"), hashlib.sha256).hexdigest()


def register_mfa_challenge(identity: dict, challenge_id: str, ttl_seconds: int = 300) -> None:
    """Persist a one-use challenge nonce before returning its signed challenge token."""
    if not 1 <= ttl_seconds <= 300:
        raise ValueError("invalid_mfa_challenge_lifetime")
    role, subject = _identity_key(identity)
    digest = _challenge_hash(challenge_id)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """DELETE FROM picho_auth_mfa_challenges
                        WHERE expires_at < NOW() - INTERVAL '1 day'
                           OR consumed_at < NOW() - INTERVAL '1 day'"""
                )
                cursor.execute(
                    """INSERT INTO picho_auth_mfa_challenges
                        (id,challenge_hash,subject,role,tenant_id,expires_at)
                       VALUES (%s,%s,%s,%s,%s,NOW() + (%s * INTERVAL '1 second'))""",
                    (str(uuid4()), digest, subject, role, identity.get("tenant_id"), ttl_seconds),
                )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc


def mfa_is_enabled(identity: dict) -> bool:
    role, subject = _identity_key(identity)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT 1 FROM picho_auth_mfa
                        WHERE role=%s AND subject=%s AND enabled_at IS NOT NULL""",
                    (role, subject),
                )
                enabled = cursor.fetchone() is not None
                if enabled:
                    _fernet()  # fail closed if the encryption key needed to verify factors is absent
                return enabled
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc


def mfa_status(identity: dict) -> dict[str, object]:
    role, subject = _identity_key(identity)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT id,enabled_at,pending_secret_encrypted
                         FROM picho_auth_mfa WHERE role=%s AND subject=%s""",
                    (role, subject),
                )
                row = cursor.fetchone()
                if row is None:
                    return {"enabled": False, "pending": False, "recovery_codes_remaining": 0}
                remaining = 0
                if row["enabled_at"] is not None:
                    _fernet()  # status must not imply MFA is usable when its key is missing
                    cursor.execute(
                        """SELECT COUNT(*) FROM picho_auth_mfa_recovery_codes
                            WHERE mfa_id=%s AND used_at IS NULL""",
                        (row["id"],),
                    )
                    remaining = int(cursor.fetchone()["count"])
                return {
                    "enabled": row["enabled_at"] is not None,
                    "pending": row["pending_secret_encrypted"] is not None,
                    "recovery_codes_remaining": remaining,
                }
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc


def begin_mfa_enrollment(identity: dict) -> dict[str, str]:
    """Create or replace a pending TOTP secret; return the plaintext secret once."""
    role, subject = _identity_key(identity)
    secret = generate_totp_secret()
    encrypted = _encrypt_secret(secret)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO picho_auth_mfa
                        (id,subject,role,pending_secret_encrypted)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT (role,subject) DO UPDATE
                         SET pending_secret_encrypted=EXCLUDED.pending_secret_encrypted,
                             updated_at=NOW()
                       WHERE picho_auth_mfa.enabled_at IS NULL
                       RETURNING id""",
                    (str(uuid4()), subject, role, encrypted),
                )
                row = cursor.fetchone()
                if row is None:
                    raise HTTPException(status_code=409, detail="mfa_already_enabled")
                _audit(cursor, subject, role, "enrollment_started")
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc

    label = quote(f"Picho Hosting:{subject}", safe="")
    issuer = quote("Picho Hosting", safe="")
    uri = (
        f"otpauth://totp/{label}?secret={secret}&issuer={issuer}"
        "&algorithm=SHA1&digits=6&period=30"
    )
    return {"secret": secret, "provisioning_uri": uri}


def confirm_mfa_enrollment(identity: dict, code: str) -> list[str] | None:
    """Enable TOTP, issue one-time recovery codes and revoke pre-MFA sessions atomically."""
    role, subject = _identity_key(identity)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT id,pending_secret_encrypted,enabled_at
                         FROM picho_auth_mfa
                        WHERE role=%s AND subject=%s FOR UPDATE""",
                    (role, subject),
                )
                row = cursor.fetchone()
                if row is None or row["enabled_at"] is not None or not row["pending_secret_encrypted"]:
                    return None
                secret = _decrypt_secret(row["pending_secret_encrypted"])
                matched_step = matching_totp_step(secret, code)
                if matched_step is None:
                    return None

                cursor.execute(
                    """UPDATE picho_auth_mfa
                          SET secret_encrypted=pending_secret_encrypted,
                              pending_secret_encrypted=NULL,
                              enabled_at=NOW(),last_totp_step=%s,updated_at=NOW()
                        WHERE id=%s""",
                    (matched_step, row["id"]),
                )
                recovery_codes: list[str] = []
                for _ in range(10):
                    raw = secrets.token_hex(6).upper()
                    formatted = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
                    recovery_codes.append(formatted)
                    cursor.execute(
                        """INSERT INTO picho_auth_mfa_recovery_codes
                            (id,mfa_id,code_hash) VALUES (%s,%s,%s)""",
                        (str(uuid4()), row["id"], _recovery_hash(formatted)),
                    )
                _audit(cursor, subject, role, "enabled")
                cursor.execute(
                    """UPDATE picho_auth_sessions
                          SET revoked_at=NOW(),revoke_reason='mfa_enabled'
                        WHERE subject=%s AND role=%s
                          AND revoked_at IS NULL AND expires_at>NOW()""",
                    (subject, role),
                )
                return recovery_codes
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc


def verify_mfa_factor(
    identity: dict, supplied_code: str, challenge_id: str | None = None
) -> bool:
    """Verify TOTP or a recovery code; consume a login challenge exactly once."""
    role, subject = _identity_key(identity)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                challenge_row = None
                if challenge_id is not None:
                    cursor.execute(
                        """SELECT id FROM picho_auth_mfa_challenges
                            WHERE challenge_hash=%s AND subject=%s AND role=%s
                              AND tenant_id IS NOT DISTINCT FROM %s::uuid
                              AND consumed_at IS NULL AND expires_at>NOW()
                            FOR UPDATE""",
                        (_challenge_hash(challenge_id), subject, role, identity.get("tenant_id")),
                    )
                    challenge_row = cursor.fetchone()
                    if challenge_row is None:
                        return False
                cursor.execute(
                    """SELECT id,secret_encrypted,last_totp_step FROM picho_auth_mfa
                        WHERE role=%s AND subject=%s AND enabled_at IS NOT NULL
                        FOR UPDATE""",
                    (role, subject),
                )
                row = cursor.fetchone()
                if row is None:
                    return False
                secret = _decrypt_secret(row["secret_encrypted"])
                matched_step = matching_totp_step(secret, supplied_code)
                if matched_step is not None:
                    cursor.execute(
                        """UPDATE picho_auth_mfa SET last_totp_step=%s,updated_at=NOW()
                            WHERE id=%s AND (last_totp_step IS NULL OR last_totp_step < %s)
                            RETURNING id""",
                        (matched_step, row["id"], matched_step),
                    )
                    if cursor.fetchone() is not None:
                        if challenge_row is not None:
                            cursor.execute(
                                "UPDATE picho_auth_mfa_challenges SET consumed_at=NOW() WHERE id=%s",
                                (challenge_row["id"],),
                            )
                        return True
                recovery_hash = _recovery_hash(supplied_code)
                cursor.execute(
                    """UPDATE picho_auth_mfa_recovery_codes
                          SET used_at=NOW()
                        WHERE mfa_id=%s AND code_hash=%s AND used_at IS NULL
                        RETURNING id""",
                    (row["id"], recovery_hash),
                )
                used = cursor.fetchone()
                if used is None:
                    return False
                _audit(cursor, subject, role, "recovery_code_used")
                if challenge_row is not None:
                    cursor.execute(
                        "UPDATE picho_auth_mfa_challenges SET consumed_at=NOW() WHERE id=%s",
                        (challenge_row["id"],),
                    )
                return True
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc


def disable_mfa(identity: dict) -> bool:
    """Disable MFA after the caller has reauthenticated and verified a current factor."""
    role, subject = _identity_key(identity)
    try:
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT id FROM picho_auth_mfa
                        WHERE role=%s AND subject=%s AND enabled_at IS NOT NULL
                        FOR UPDATE""",
                    (role, subject),
                )
                row = cursor.fetchone()
                if row is None:
                    return False
                _audit(cursor, subject, role, "disabled")
                cursor.execute("DELETE FROM picho_auth_mfa WHERE id=%s", (row["id"],))
                cursor.execute(
                    """UPDATE picho_auth_sessions
                          SET revoked_at=NOW(),revoke_reason='mfa_disabled'
                        WHERE subject=%s AND role=%s
                          AND revoked_at IS NULL AND expires_at>NOW()""",
                    (subject, role),
                )
                return True
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="mfa_store_unavailable") from exc
