"""Small, dependency-light authentication primitives for Picho PH-02.

This first milestone supports one operator/bootstrap identity supplied through
protected environment variables. Customer identity management is deliberately
not implied by this implementation.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import time
import uuid
from typing import Any

from app.sessions import validate_session

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ISSUER = "picho-control-plane"
TOKEN_TTL_SECONDS = 3600
bearer_scheme = HTTPBearer(auto_error=False)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.b64decode(padded, altchars=b"-_", validate=True)


def auth_config() -> tuple[str, str, str]:
    email = os.getenv("PICHO_BOOTSTRAP_EMAIL", "").strip().lower()
    password = os.getenv("PICHO_BOOTSTRAP_PASSWORD", "")
    secret = os.getenv("PICHO_AUTH_SECRET", "")
    if not email or not password or len(secret.encode("utf-8")) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication_not_configured",
        )
    return email, password, secret


def issue_access_token(
    subject: str,
    role: str,
    secret: str,
    now: int | None = None,
    tenant_id: str | None = None,
    session_id: str | None = None,
    ttl_seconds: int = TOKEN_TTL_SECONDS,
    purpose: str | None = None,
) -> str:
    if not 1 <= ttl_seconds <= TOKEN_TTL_SECONDS:
        raise ValueError("invalid_token_lifetime")
    issued_at = int(time.time()) if now is None else now
    payload = {
        "iss": ISSUER,
        "sub": subject,
        "role": role,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    if purpose is not None:
        if purpose != "mfa_challenge":
            raise ValueError("invalid_token_purpose")
        payload["purpose"] = purpose
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
        payload["email_verified"] = True
    payload["sid"] = session_id or str(uuid.uuid4())
    body = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + _b64encode(signature)


def verify_access_token(token: str, secret: str, now: int | None = None) -> dict[str, Any]:
    try:
        if not isinstance(token, str) or len(token) > 8192:
            raise ValueError("token_size")
        body, supplied_signature = token.split(".", 1)
        if not body or not supplied_signature or "." in supplied_signature:
            raise ValueError("token_format")
        expected_signature = hmac.new(
            secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_b64decode(supplied_signature), expected_signature):
            raise ValueError("signature")
        payload = json.loads(_b64decode(body))
        if not isinstance(payload, dict):
            raise ValueError("payload")
        current_time = int(time.time()) if now is None else now
        if payload.get("iss") != ISSUER:
            raise ValueError("issuer")
        if not isinstance(payload.get("sub"), str) or not payload["sub"]:
            raise ValueError("subject")
        if (not isinstance(payload.get("exp"), int) or isinstance(payload.get("exp"), bool)
                or payload["exp"] <= current_time):
            raise ValueError("expiry")
        if (not isinstance(payload.get("iat"), int) or isinstance(payload.get("iat"), bool)
                or payload["iat"] > current_time + 60):
            raise ValueError("issued_at")
        if payload["exp"] <= payload["iat"] or payload["exp"] - payload["iat"] > TOKEN_TTL_SECONDS:
            raise ValueError("token_lifetime")
        if payload.get("role") not in {"operator", "customer"}:
            raise ValueError("role")
        if payload.get("purpose") not in {None, "mfa_challenge"}:
            raise ValueError("purpose")
        if payload.get("role") == "customer":
            if not isinstance(payload.get("tenant_id"), str):
                raise ValueError("tenant")
            # Tokens minted before PH-10.2 lack this claim and are rejected on upgrade.
            if payload.get("email_verified") is not True:
                raise ValueError("email_verification")
        return payload
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_or_expired_token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def authenticate_bootstrap_user(email: str, password: str) -> dict[str, str]:
    configured_email, configured_password, _ = auth_config()
    normalized_email = email.strip().lower()
    email_ok = hmac.compare_digest(normalized_email.encode(), configured_email.encode())
    password_ok = hmac.compare_digest(password.encode(), configured_password.encode())
    if not (email_ok and password_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return {"sub": configured_email, "role": "operator"}


def current_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="bearer_token_required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _, _, secret = auth_config()
    identity = verify_access_token(credentials.credentials, secret)
    if identity.get("purpose") is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_or_expired_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    session_id = identity.get("sid")
    if not isinstance(session_id, str) or not session_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session_invalid_or_revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )
    validate_session(session_id, identity)
    return identity
