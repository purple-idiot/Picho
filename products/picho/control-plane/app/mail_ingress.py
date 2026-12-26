"""Authenticated HTTP-to-SMTP ingress for Cloudflare Email Routing Workers.

Only the signed ingress endpoint is exposed through Caddy. SMTP delivery is
handed to Postfix on the private mail bridge, where virtual-domain and mailbox
maps remain authoritative.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import os
import re
import smtplib
import sqlite3
import time
from uuid import uuid4
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Picho Mail Ingress", docs_url=None, redoc_url=None)
STATE = Path(os.getenv("PICHO_MAIL_INGRESS_STATE", "/var/lib/picho-mail-ingress/state.sqlite3"))
MAX_BYTES = int(os.getenv("PICHO_MAIL_INGRESS_MAX_BYTES", str(25 * 1024 * 1024)))
SMTP_HOST = os.getenv("PICHO_MAIL_INGRESS_SMTP_HOST", "postfix")
SMTP_PORT = int(os.getenv("PICHO_MAIL_INGRESS_SMTP_PORT", "25"))
ADDRESS = re.compile(r"^[^\s<>@]+@[^\s<>@]+$")


def _secret() -> bytes:
    value = os.getenv("PICHO_MAIL_INGRESS_SECRET", "")
    if len(value) < 32:
        raise RuntimeError("mail_ingress_secret_not_configured")
    return value.encode()


def _db() -> sqlite3.Connection:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STATE, timeout=15)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS accepted_messages (
        message_key TEXT PRIMARY KEY, body_sha256 TEXT NOT NULL,
        accepted_at INTEGER NOT NULL
    )""")
    return db


@app.get("/health/live")
def health():
    return {"status": "ok"}


@app.post("/v1/inbound")
async def inbound(request: Request):
    declared_size = request.headers.get("content-length", "")
    if declared_size:
        try:
            if int(declared_size) > MAX_BYTES:
                return JSONResponse({"error": "invalid_message_size"}, status_code=413)
        except ValueError:
            return JSONResponse({"error": "invalid_content_length"}, status_code=400)
    body_buffer = bytearray()
    async for chunk in request.stream():
        body_buffer.extend(chunk)
        if len(body_buffer) > MAX_BYTES:
            return JSONResponse({"error": "invalid_message_size"}, status_code=413)
    body = bytes(body_buffer)
    if not body:
        return JSONResponse({"error": "invalid_message_size"}, status_code=413)

    sender = request.headers.get("x-picho-from", "")
    recipient = request.headers.get("x-picho-to", "")
    message_id = request.headers.get("x-picho-message-id", "")
    timestamp = request.headers.get("x-picho-timestamp", "")
    signature = request.headers.get("x-picho-signature", "")
    if sender and not ADDRESS.fullmatch(sender):
        return JSONResponse({"error": "invalid_envelope_sender"}, status_code=400)
    if not ADDRESS.fullmatch(recipient):
        return JSONResponse({"error": "invalid_envelope_recipient"}, status_code=400)
    if len(message_id) > 998 or "\r" in message_id or "\n" in message_id:
        return JSONResponse({"error": "invalid_message_id"}, status_code=400)
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError):
        return JSONResponse({"error": "invalid_timestamp"}, status_code=401)
    if abs(int(time.time()) - sent_at) > 300:
        return JSONResponse({"error": "stale_timestamp"}, status_code=401)

    try:
        secret = _secret()
    except RuntimeError:
        return JSONResponse({"error": "ingress_not_configured"}, status_code=503)
    signed = timestamp.encode() + b"\n" + sender.encode() + b"\n" + recipient.encode() + b"\n" + message_id.encode() + b"\n" + body
    expected = hmac.new(secret, signed, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    body_hash = hashlib.sha256(body).hexdigest()
    # Cloudflare can redeliver an Email Worker invocation after a transient failure.
    # Scope Message-ID to the envelope recipient; never hash raw MIME as a fallback
    # because transit headers can change between attempts.
    message_key = (hashlib.sha256((recipient + "\n" + message_id).encode()).hexdigest()
                   if message_id else uuid4().hex)
    lock_path = STATE.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        db = _db()
        try:
            prior = db.execute(
                "SELECT 1 FROM accepted_messages WHERE message_key=?", (message_key,)
            ).fetchone()
            if prior:
                return {"status": "already_accepted"}

            try:
                with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
                    smtp.ehlo("picho-mail-ingress")
                    code, response = smtp.mail(sender or "")
                    if code >= 500:
                        return JSONResponse({"error": "postfix_sender_rejected"}, status_code=422)
                    if code >= 400:
                        return JSONResponse({"error": "postfix_temporarily_unavailable"}, status_code=503)
                    code, response = smtp.rcpt(recipient)
                    if code >= 500:
                        return JSONResponse({"error": "postfix_recipient_rejected"}, status_code=422)
                    if code >= 400:
                        return JSONResponse({"error": "postfix_temporarily_unavailable"}, status_code=503)
                    code, response = smtp.data(body)
                    if code >= 500:
                        return JSONResponse({"error": "postfix_message_rejected"}, status_code=422)
                    if code != 250:
                        return JSONResponse({"error": "postfix_temporarily_unavailable"}, status_code=503)
            except (OSError, smtplib.SMTPException, RuntimeError):
                return JSONResponse({"error": "mail_server_temporarily_unavailable"}, status_code=503)

            db.execute(
                "INSERT INTO accepted_messages(message_key,body_sha256,accepted_at) VALUES(?,?,?)",
                (message_key, body_hash, int(time.time())),
            )
            db.commit()
            return {"status": "accepted"}
        finally:
            db.close()
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
