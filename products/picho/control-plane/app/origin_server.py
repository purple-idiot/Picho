"""Read-only static origin. It serves only verified domains with an active published release."""
from __future__ import annotations

import os
from urllib.parse import urlsplit
from pathlib import Path, PurePosixPath
from uuid import UUID

import psycopg
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from psycopg.rows import dict_row

from app.domains import normalize_domain

app = FastAPI(title="Picho Static Origin", docs_url=None, redoc_url=None, openapi_url=None)


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=2,
        row_factory=dict_row,
    )


def resolve_site(hostname: str) -> dict | None:
    """Resolve an explicitly verified hostname, or its www alias to the verified apex.

    An explicitly registered www hostname always takes precedence. If that
    registration is pending, disabled, or otherwise not publishable, do not
    fall back to another tenant's apex domain.
    """
    parent = hostname[4:] if hostname.startswith("www.") else hostname
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT d.hostname,d.tenant_id,d.site_id,s.published_release_id
                   FROM picho.picho_domains d
                   JOIN picho.picho_sites s ON s.id=d.site_id
                   JOIN picho.picho_site_releases r ON r.id=s.published_release_id
                   WHERE (d.hostname=%s OR
                         (d.hostname=%s AND NOT EXISTS (
                             SELECT 1 FROM picho.picho_domains exact
                             WHERE exact.hostname=%s
                         )))
                     AND d.status='verified' AND s.status='active'
                     AND r.publish_status='published' AND d.tenant_id=s.tenant_id
                   ORDER BY CASE WHEN d.hostname=%s THEN 0 ELSE 1 END
                   LIMIT 1""",
                (hostname, parent, hostname, hostname),
            )
            return cursor.fetchone()


def resolve_static_file(site: dict, request_path: str) -> Path:
    tenant_id = str(UUID(str(site["tenant_id"])))
    site_id = str(UUID(str(site["site_id"])))
    release_id = str(UUID(str(site["published_release_id"])))
    root = (Path(os.getenv("PICHO_SITE_ROOT", "/var/lib/picho/sites")) /
            tenant_id / site_id / release_id).resolve()
    if not root.is_dir():
        raise FileNotFoundError
    raw = request_path or "index.html"
    raw = raw.replace(chr(92), "/")
    parts = raw.split("/")
    if any(part in {"..", "."} or "\x00" in part for part in parts):
        raise PermissionError
    if any(part.lower() in {".git", ".env", ".htaccess", ".htpasswd", ".picho", ".ssh", ".aws", ".npmrc", ".netrc"} or part.lower().startswith((".env", ".git")) for part in parts):
        raise PermissionError
    relative = PurePosixPath(*[part for part in parts if part])
    candidate = (root / Path(*relative.parts)).resolve()
    if not candidate.is_relative_to(root):
        raise PermissionError
    if candidate.is_dir():
        candidate = (candidate / "index.html").resolve()
    if not candidate.is_file() or not candidate.is_relative_to(root):
        raise FileNotFoundError
    return candidate


@app.get("/internal/tls/authorize", include_in_schema=False)
def authorize_certificate(domain: str = Query(min_length=3, max_length=253)):
    """Allow Caddy to issue TLS only for a verified domain with a live publication."""
    try:
        hostname = normalize_domain(domain)
    except (UnicodeError, ValueError):
        raise HTTPException(status_code=404, detail="domain_not_authorized")
    configured_webmail_host = os.getenv("PICHO_WEBMAIL_HOSTNAME", "").strip().lower().rstrip(".")
    try:
        configured_webmail_host = normalize_domain(configured_webmail_host)
    except (UnicodeError, ValueError):
        configured_webmail_host = None
    if configured_webmail_host and hostname == configured_webmail_host:
        if os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").lower() != "true":
            raise HTTPException(status_code=404, detail="domain_not_authorized")
        try:
            webmail_url = urlsplit(os.getenv("PICHO_WEBMAIL_URL", ""))
            webmail_valid = (
                webmail_url.scheme == "https"
                and webmail_url.hostname == configured_webmail_host
                and webmail_url.port in (None, 443)
                and webmail_url.username is None
                and webmail_url.password is None
                and webmail_url.path in ("", "/")
                and not webmail_url.query
                and not webmail_url.fragment
            )
        except ValueError:
            webmail_valid = False
        if not webmail_valid:
            raise HTTPException(status_code=404, detail="domain_not_authorized")
        return Response(status_code=204)
    # Customer mail endpoints use the same universal Postfix/Dovecot
    # infrastructure, but each tenant owns mail.<their-domain>. Authorize
    # only the exact hostname derived from a verified Picho mail-domain row.
    if hostname.startswith("mail."):
        mail_domain = hostname[5:]
        try:
            with _connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """SELECT 1
                           FROM picho.picho_mail_domains
                           WHERE lower(domain_name) = %s
                             AND status IN ('verified', 'active')
                           LIMIT 1""",
                        (mail_domain,),
                    )
                    mail_domain_exists = cursor.fetchone() is not None
        except psycopg.Error:
            raise HTTPException(status_code=503, detail="authorization_unavailable")
        if not mail_domain_exists:
            raise HTTPException(status_code=404, detail="domain_not_authorized")
        return Response(status_code=204)
    try:
        site = resolve_site(hostname)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="authorization_unavailable")
    if site is None:
        raise HTTPException(status_code=404, detail="domain_not_authorized")
    return Response(status_code=204)


@app.get("/health")
def health():
    return {"status": "ok", "service": "picho-static-origin"}


@app.get("/{requested_path:path}")
def serve_site(request: Request, requested_path: str = ""):
    hostname = (request.headers.get("host") or "").split(":", 1)[0].rstrip(".").lower()
    if not hostname or hostname in {"localhost", "127.0.0.1"}:
        raise HTTPException(status_code=404, detail="site_not_found")
    try:
        site = resolve_site(hostname)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="origin_temporarily_unavailable")
    if site is None:
        raise HTTPException(status_code=404, detail="site_not_found")
    try:
        file_path = resolve_static_file(site, requested_path)
    except PermissionError:
        raise HTTPException(status_code=404, detail="file_not_found")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="file_not_found")
    response = FileResponse(file_path)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Cache-Control"] = "no-cache" if file_path.name in {"index.html", "404.html"} else "public, max-age=300"
    return response
