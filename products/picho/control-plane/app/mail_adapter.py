"""Private HTTPS adapter for Picho Mail server-side provisioning.

The adapter has no database or Docker-socket access. It accepts only signed,
fresh, idempotent worker requests and atomically maintains Postfix texthash maps.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

app = FastAPI(title="Picho Mail Provisioning Adapter", docs_url=None, redoc_url=None)
MAP_ROOT = Path(os.getenv("PICHO_MAIL_MAP_ROOT", "/var/lib/picho-mail/maps"))
STATE_DB = Path(os.getenv("PICHO_MAIL_ADAPTER_STATE", "/var/lib/picho-mail/state/adapter.sqlite3"))
DKIM_ROOT = Path(os.getenv("PICHO_MAIL_DKIM_ROOT", "/var/lib/picho-mail/dkim"))
MAX_BODY = 1_048_576
DOMAIN = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))+$")
LOCAL = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,63}$")
HASH = re.compile(r"^\$6\$[A-Za-z0-9./=$]{20,200}$")
SELECTOR = re.compile(r"^[a-zA-Z0-9_-]{1,63}$")
MAPS = ("virtual_domains", "virtual_mailboxes", "virtual_aliases")


def _token() -> bytes:
    value = os.getenv("PICHO_MAIL_PROVISIONER_TOKEN", "")
    if len(value) < 32:
        raise RuntimeError("adapter_token_not_configured")
    return value.encode()


def _connect():
    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STATE_DB, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS requests (idempotency_key TEXT PRIMARY KEY, body_sha256 TEXT NOT NULL, response TEXT NOT NULL, created_at INTEGER NOT NULL)")
    return db


def _address(value: str) -> tuple[str, str, str]:
    if not isinstance(value, str) or value.count("@") != 1:
        raise ValueError("invalid_email")
    local, domain = value.lower().split("@", 1)
    if not LOCAL.fullmatch(local) or not DOMAIN.fullmatch(domain):
        raise ValueError("invalid_email")
    return local, domain, local + "@" + domain


def _read_map(name: str) -> dict[str, str]:
    path = MAP_ROOT / name
    result = {}
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split(None, 1)
            if len(fields) == 2:
                result[fields[0]] = fields[1]
    return result


def _write_map(name: str, entries: dict[str, str]) -> None:
    MAP_ROOT.mkdir(parents=True, exist_ok=True)
    target = MAP_ROOT / name
    lines = "".join(f"{key} {value}\n" for key, value in sorted(entries.items()))
    fd, temp_name = tempfile.mkstemp(prefix=f".{name}.", dir=MAP_ROOT, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o640)
            stream.write(lines)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        dir_fd = os.open(MAP_ROOT, os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _prune_virtual_domain(domain: str) -> None:
    """Remove the Postfix virtual-domain entry only after its addresses are gone."""
    mailbox_addresses = _read_map("virtual_mailboxes")
    alias_addresses = _read_map("virtual_aliases")
    suffix = "@" + domain.lower()
    if any(key.lower().endswith(suffix) for key in mailbox_addresses):
        return
    if any(key.lower().endswith(suffix) for key in alias_addresses):
        return
    _save_maps({"virtual_domains": {domain.lower(): None}})


def _write_dkim_maps(domain: str, selector: str) -> None:
    """Atomically publish selector and key-path maps consumed by Rspamd."""
    DKIM_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = DKIM_ROOT / ".dkim-maps.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        selector_map = DKIM_ROOT / "selector.map"
        path_map = DKIM_ROOT / "path.map"

        def read_entries(path: Path) -> dict[str, str]:
            entries = {}
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    fields = line.split(None, 1)
                    if len(fields) == 2:
                        entries[fields[0]] = fields[1]
            return entries

        selector_entries = read_entries(selector_map)
        path_entries = read_entries(path_map)
        selector_entries[domain] = selector
        path_entries[domain] = f"/var/lib/rspamd/dkim/{domain}.{selector}.key"

        for target, entries in ((selector_map, selector_entries), (path_map, path_entries)):
            fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=DKIM_ROOT, text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    os.fchmod(stream.fileno(), 0o644)
                    stream.write("".join(f"{key} {value}\n" for key, value in sorted(entries.items())))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _remove_dkim_maps(domain: str, selector: str) -> None:
    """Remove only this domain's unchanged DKIM selector, path and key file."""
    DKIM_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = DKIM_ROOT / ".dkim-maps.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        selector_map = DKIM_ROOT / "selector.map"
        path_map = DKIM_ROOT / "path.map"

        def read_entries(path: Path) -> dict[str, str]:
            entries = {}
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    fields = line.split(None, 1)
                    if len(fields) == 2:
                        entries[fields[0]] = fields[1]
            return entries

        selector_entries = read_entries(selector_map)
        path_entries = read_entries(path_map)
        expected_path = f"/var/lib/rspamd/dkim/{domain}.{selector}.key"
        if selector_entries.get(domain) not in (None, selector):
            raise ValueError("dkim_selector_changed_requires_review")
        if path_entries.get(domain) not in (None, expected_path):
            raise ValueError("dkim_path_changed_requires_review")
        selector_entries.pop(domain, None)
        path_entries.pop(domain, None)

        for target, entries in ((selector_map, selector_entries), (path_map, path_entries)):
            fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=DKIM_ROOT, text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    os.fchmod(stream.fileno(), 0o644)
                    stream.write("".join(f"{key} {value}\n" for key, value in sorted(entries.items())))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
        (DKIM_ROOT / f"{domain}.{selector}.key").unlink(missing_ok=True)
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _save_maps(changes: dict[str, dict[str, str | None]]) -> None:
    MAP_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = MAP_ROOT / ".adapter.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        current = {name: _read_map(name) for name in MAPS}
        for name, updates in changes.items():
            for key, value in updates.items():
                if value is None:
                    current[name].pop(key, None)
                else:
                    current[name][key] = value
        for name in MAPS:
            if name in changes:
                _write_map(name, current[name])
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _apply(path: str, payload: dict) -> dict:
    if path == "/v1/mailboxes" and payload.get("_method") == "POST":
        local, domain, email = _address(payload.get("email"))
        password_hash = payload.get("password_hash", "")
        quota = payload.get("quota_bytes")
        if not HASH.fullmatch(password_hash):
            raise ValueError("invalid_password_hash")
        if not isinstance(quota, int) or not 10 * 1024 * 1024 <= quota <= 1024 * 1024**3:
            raise ValueError("invalid_quota")
        _save_maps({
            "virtual_domains": {domain: "OK"},
            "virtual_mailboxes": {email: f"{domain}/{local}/Maildir/"},
        })
        return {"status": "provisioned", "email": email}

    match = re.fullmatch(r"/v1/mailboxes/([0-9a-fA-F-]{36})/(password|quota|suspend|reactivate)", path)
    if match:
        UUID(match.group(1))
        action = match.group(2)
        if action == "password":
            if not HASH.fullmatch(payload.get("password_hash", "")):
                raise ValueError("invalid_password_hash")
            return {"status": "password_database_updated"}
        if action == "quota":
            quota = payload.get("quota_bytes")
            if not isinstance(quota, int) or not 10 * 1024 * 1024 <= quota <= 1024 * 1024**3:
                raise ValueError("invalid_quota")
            return {"status": "quota_database_updated"}
        local, domain, email = _address(payload.get("email"))
        if action == "suspend":
            _save_maps({"virtual_mailboxes": {email: None}})
            return {"status": "suspended", "email": email}
        _save_maps({
            "virtual_domains": {domain: "OK"},
            "virtual_mailboxes": {email: f"{domain}/{local}/Maildir/"},
        })
        return {"status": "reactivated", "email": email}

    match = re.fullmatch(r"/v1/mailboxes/([0-9a-fA-F-]{36})", path)
    if match:
        UUID(match.group(1))
        local, domain, email = _address(payload.get("email"))
        aliases = _read_map("virtual_aliases")
        alias_removals = {key: None for key, value in aliases.items() if value.lower() == email}
        _save_maps({"virtual_mailboxes": {email: None}, "virtual_aliases": alias_removals})
        _prune_virtual_domain(domain)
        return {"status": "deleted", "email": email}

    if path == "/v1/aliases" and payload.get("_method") == "POST":
        _, domain, address = _address(payload.get("address"))
        _, _, destination = _address(payload.get("destination"))
        _save_maps({
            "virtual_domains": {domain: "OK"},
            "virtual_aliases": {address: destination},
        })
        return {"status": "alias_created", "address": address}

    match = re.fullmatch(r"/v1/aliases/([0-9a-fA-F-]{36})", path)
    if match:
        UUID(match.group(1))
        _, _, address = _address(payload.get("address"))
        _save_maps({"virtual_aliases": {address: None}})
        _, domain, _ = _address(address)
        _prune_virtual_domain(domain)
        return {"status": "alias_deleted", "address": address}

    match = re.fullmatch(r"/v1/domains/([0-9a-fA-F-]{36})/dkim", path)
    if match:
        UUID(match.group(1))
        domain = payload.get("domain_name", "").lower()
        selector = payload.get("selector", "")
        private_key = payload.get("private_key_pem", "")
        if not DOMAIN.fullmatch(domain) or not SELECTOR.fullmatch(selector):
            raise ValueError("invalid_dkim_identity")
        if not isinstance(private_key, str) or "-----BEGIN" not in private_key or "PRIVATE KEY-----" not in private_key:
            raise ValueError("invalid_dkim_private_key")
        DKIM_ROOT.mkdir(parents=True, exist_ok=True)
        target = DKIM_ROOT / f"{domain}.{selector}.key"
        fd, temp_name = tempfile.mkstemp(prefix=".dkim.", dir=DKIM_ROOT)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o640)
                stream.write(private_key.rstrip() + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        _write_dkim_maps(domain, selector)
        return {"status": "dkim_key_installed", "domain": domain, "selector": selector}

    match = re.fullmatch(r"/v1/domains/([0-9a-fA-F-]{36})", path)
    if match and payload.get("_method") == "DELETE":
        UUID(match.group(1))
        domain = payload.get("domain_name", "").lower()
        selector = payload.get("selector", "")
        if not DOMAIN.fullmatch(domain) or not SELECTOR.fullmatch(selector):
            raise ValueError("invalid_dkim_identity")
        _remove_dkim_maps(domain, selector)
        return {"status": "dkim_key_deleted", "domain": domain, "selector": selector}

    raise ValueError("unsupported_adapter_route")


@app.get("/health/live")
def health():
    return {"status": "ok"}


@app.post("/v1/mailboxes")
async def mailbox_create(request: Request):
    return await _handle(request, "/v1/mailboxes", "POST")


@app.patch("/v1/mailboxes/{resource_id}/password")
async def mailbox_password(request: Request, resource_id: str):
    return await _handle(request, f"/v1/mailboxes/{resource_id}/password", "PATCH")


@app.patch("/v1/mailboxes/{resource_id}/quota")
async def mailbox_quota(request: Request, resource_id: str):
    return await _handle(request, f"/v1/mailboxes/{resource_id}/quota", "PATCH")


@app.post("/v1/mailboxes/{resource_id}/suspend")
async def mailbox_suspend(request: Request, resource_id: str):
    return await _handle(request, f"/v1/mailboxes/{resource_id}/suspend", "POST")


@app.post("/v1/mailboxes/{resource_id}/reactivate")
async def mailbox_reactivate(request: Request, resource_id: str):
    return await _handle(request, f"/v1/mailboxes/{resource_id}/reactivate", "POST")


@app.delete("/v1/mailboxes/{resource_id}")
async def mailbox_delete(request: Request, resource_id: str):
    return await _handle(request, f"/v1/mailboxes/{resource_id}", "DELETE")


@app.post("/v1/aliases")
async def alias_create(request: Request):
    return await _handle(request, "/v1/aliases", "POST")

@app.delete("/v1/aliases/{resource_id}")
async def alias_delete(request: Request, resource_id: str):
    return await _handle(request, f"/v1/aliases/{resource_id}", "DELETE")


@app.post("/v1/domains/{resource_id}/dkim")
async def domain_dkim(request: Request, resource_id: str):
    return await _handle(request, f"/v1/domains/{resource_id}/dkim", "POST")

@app.delete("/v1/domains/{resource_id}")
async def domain_delete(request: Request, resource_id: str):
    return await _handle(request, f"/v1/domains/{resource_id}", "DELETE")


async def _handle(request: Request, path: str, method: str):
    body = await request.body()
    if len(body) > MAX_BODY:
        return JSONResponse({"error": "request_too_large"}, status_code=413)
    token = os.getenv("PICHO_MAIL_PROVISIONER_TOKEN", "").encode()
    authorization = request.headers.get("authorization", "")
    timestamp = request.headers.get("x-picho-timestamp", "")
    signature = request.headers.get("x-picho-signature", "")
    idem = request.headers.get("idempotency-key", "")
    if len(token) < 32 or not hmac.compare_digest(authorization, "Bearer " + token.decode()):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        sent = int(timestamp)
    except (TypeError, ValueError):
        return JSONResponse({"error": "invalid_timestamp"}, status_code=401)
    if abs(int(time.time()) - sent) > 300:
        return JSONResponse({"error": "stale_timestamp"}, status_code=401)
    expected = hmac.new(token, timestamp.encode() + b"\n" + method.encode() + b"\n" + path.encode() + b"\n" + body, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)
    if not re.fullmatch(r"[A-Za-z0-9:_-]{8,200}", idem):
        return JSONResponse({"error": "invalid_idempotency_key"}, status_code=400)
    try:
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("json_object_required")
        payload["_method"] = method
        body_hash = hashlib.sha256(body).hexdigest()
        db = _connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT body_sha256,response FROM requests WHERE idempotency_key=?", (idem,)).fetchone()
            if prior:
                if prior[0] != body_hash:
                    return JSONResponse({"error": "idempotency_conflict"}, status_code=409)
                return JSONResponse(json.loads(prior[1]), status_code=200)
            result = _apply(path, payload)
            response = json.dumps(result, sort_keys=True, separators=(",", ":"))
            db.execute("INSERT INTO requests(idempotency_key,body_sha256,response,created_at) VALUES(?,?,?,?)",
                       (idem, body_hash, response, int(time.time())))
            db.commit()
            return JSONResponse(result, status_code=200)
        finally:
            db.close()
    except (ValueError, TypeError, KeyError) as exc:
        return JSONResponse({"error": str(exc)[:80]}, status_code=422)
    except Exception:
        return JSONResponse({"error": "adapter_operation_failed"}, status_code=500)


if __name__ == "__main__":
    cert = os.getenv("PICHO_MAIL_ADAPTER_TLS_CERT", "/run/picho-mail/tls/fullchain.pem")
    key = os.getenv("PICHO_MAIL_ADAPTER_TLS_KEY", "/run/picho-mail/tls/privkey.pem")
    if not Path(cert).is_file() or not Path(key).is_file():
        raise SystemExit("Picho Mail adapter requires mounted TLS certificate and key")
    uvicorn.run(app, host="0.0.0.0", port=8443, ssl_certfile=cert, ssl_keyfile=key)
