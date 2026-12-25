"""Password and short-lived JWT primitives for Picho."""
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from pwdlib import PasswordHash

_password_hash = PasswordHash.recommended()
_ALLOWED_ROLES = {"platform_admin", "owner", "admin", "billing", "developer", "viewer"}


def hash_password(password: str) -> str:
    if len(password) < 12 or len(password) > 128:
        raise ValueError("password_length_must_be_between_12_and_128")
    return _password_hash.hash(password)


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        return _password_hash.verify(password, encoded_hash)
    except (ValueError, TypeError):
        return False


def _jwt_secret() -> str:
    secret = os.getenv("PICHO_JWT_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError("PICHO_JWT_SECRET_must_contain_at_least_32_bytes")
    return secret


def create_access_token(
    *, subject: str, roles: list[str], customer_id: str | None = None,
    expires_minutes: int = 15,
) -> str:
    if not subject:
        raise ValueError("token_subject_required")
    if not roles or any(role not in _ALLOWED_ROLES for role in roles):
        raise ValueError("token_roles_invalid")
    if not 1 <= expires_minutes <= 30:
        raise ValueError("token_lifetime_must_be_between_1_and_30_minutes")
    now = datetime.now(timezone.utc)
    claims: dict[str, Any] = {
        "iss": os.getenv("PICHO_JWT_ISSUER", "picho-control-plane"),
        "aud": os.getenv("PICHO_JWT_AUDIENCE", "picho-panel"),
        "sub": subject,
        "roles": roles,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }
    if customer_id is not None:
        claims["customer_id"] = customer_id
    return jwt.encode(claims, _jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        _jwt_secret(),
        algorithms=["HS256"],
        issuer=os.getenv("PICHO_JWT_ISSUER", "picho-control-plane"),
        audience=os.getenv("PICHO_JWT_AUDIENCE", "picho-panel"),
        options={"require": ["exp", "iat", "nbf", "iss", "aud", "sub", "roles"]},
    )
