"""Tenant-scoped custom domain registration and DNS TXT ownership verification."""
from __future__ import annotations
import os
import re
import secrets
from typing import Any
from uuid import UUID, uuid4

import dns.exception
import dns.resolver
import psycopg
from psycopg.rows import dict_row

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain(value: str) -> str:
    domain = value.strip().rstrip(".").encode("idna").decode("ascii").lower()
    if len(domain) > 253 or "." not in domain:
        raise ValueError("invalid_domain")
    labels = domain.split(".")
    if any(not _LABEL.fullmatch(label) for label in labels):
        raise ValueError("invalid_domain")
    return domain


def _connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"),port=int(os.getenv("PGPORT","5432")),
        dbname=os.getenv("PGDATABASE","picho"),user=os.getenv("PGUSER","picho"),
        password=os.getenv("PGPASSWORD",""),connect_timeout=3,row_factory=dict_row)


def create_domain(tenant_id: str, site_id: UUID | None, hostname: str) -> dict[str, Any]:
    """Register a tenant-owned hostname before or after a website project exists."""
    domain = normalize_domain(hostname)
    token = "picho-verify=" + secrets.token_urlsafe(24)
    with _connect() as connection:
        with connection.cursor() as cursor:
            if site_id is not None:
                cursor.execute("SELECT id FROM picho_sites WHERE tenant_id=%s AND id=%s",
                               (tenant_id, str(site_id)))
                if cursor.fetchone() is None:
                    raise LookupError("site_not_found")
            cursor.execute("""INSERT INTO picho_domains (id,tenant_id,site_id,hostname,verification_token)
                VALUES (%s,%s,%s,%s,%s)
                RETURNING id,site_id,hostname,verification_token,status,verified_at,created_at""",
                (str(uuid4()), tenant_id, str(site_id) if site_id is not None else None, domain, token))
            return cursor.fetchone()


def list_domains(tenant_id: str) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT d.id,d.site_id,d.hostname,d.verification_token,d.status,d.verified_at,d.created_at,
                s.name AS site_name,s.slug AS site_slug,s.status AS site_status,
                s.published_release_id FROM picho_domains d
                LEFT JOIN picho_sites s ON s.id=d.site_id WHERE d.tenant_id=%s ORDER BY d.created_at DESC""",
                (tenant_id,))
            return list(cursor.fetchall())


def verify_domain(tenant_id: str, domain_id: UUID) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,hostname,verification_token,status FROM picho_domains
                WHERE tenant_id=%s AND id=%s""",(tenant_id,str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return None
            # Only pending challenges are eligible for verification. A disabled
            # domain must remain disabled until an explicit lifecycle action changes it.
            if record["status"] != "pending":
                return record
            hostname = record["hostname"]
            token = record["verification_token"]
    # Resolver construction can fail when the container has missing or malformed
    # system resolver configuration. Keep verification pending instead of raising 500.
    found = False
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 4.0
        resolver.timeout = 2.0
        answers = resolver.resolve("_picho-verification." + hostname, "TXT")
        found = any(
            token == b"".join(
                part if isinstance(part, bytes) else str(part).encode()
                for part in answer.strings
            ).decode("utf-8", "replace")
            for answer in answers
        )
    except (dns.exception.DNSException, OSError, ValueError):
        found = False
    if not found:
        return {"id":str(domain_id),"hostname":hostname,"status":"pending","verified":False}
    # Compare the exact challenge that was resolved. If a customer rotated the
    # token while DNS lookup was in flight, an answer for the old token must not
    # verify the newly issued challenge.
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_domains SET status='verified',verified_at=NOW()
                WHERE tenant_id=%s AND id=%s AND verification_token=%s
                  AND status='pending'
                RETURNING id,hostname,status,verified_at""",
                (tenant_id, str(domain_id), token))
            verified = cursor.fetchone()
            if verified is not None:
                return verified
            cursor.execute("""SELECT id,hostname,status FROM picho_domains
                WHERE tenant_id=%s AND id=%s""", (tenant_id, str(domain_id)))
            current = cursor.fetchone()
            if current is None:
                return None
            return {**current, "verified": current["status"] == "verified"}


def list_all_domains() -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT d.id,d.hostname,d.status,d.created_at,d.verified_at,
                s.name AS site_name,t.name AS tenant_name FROM picho_domains d
                LEFT JOIN picho_sites s ON s.id=d.site_id JOIN picho_tenants t ON t.id=d.tenant_id
                ORDER BY d.created_at DESC""")
            return list(cursor.fetchall())


def regenerate_domain_token(tenant_id: str, domain_id: UUID, actor: str) -> dict[str, Any] | None:
    """Rotate a pending domain's DNS ownership challenge and audit the change."""
    token = "picho-verify=" + secrets.token_urlsafe(24)
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_domains SET verification_token=%s
                WHERE tenant_id=%s AND id=%s AND status='pending'
                RETURNING id,tenant_id,hostname,verification_token,status,verified_at""",
                (token, tenant_id, str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return None
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'verification_token_regenerated',%s)""",
                (str(domain_id), record["tenant_id"], record["hostname"], actor))
            return record


def reassign_customer_domain(tenant_id: str, domain_id: UUID, site_id: UUID, actor: str) -> dict[str, Any] | None:
    """Move a tenant-owned domain to another website in the same tenant."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            # Serialize reassignment against site suspension/deletion so a
            # verified domain cannot be attached to a target that changes state
            # after the eligibility check.
            cursor.execute("""SELECT id,status,published_release_id FROM picho_sites
                WHERE tenant_id=%s AND id=%s FOR UPDATE""",
                (tenant_id, str(site_id)))
            target_site = cursor.fetchone()
            if target_site is None:
                raise LookupError("site_not_found")
            cursor.execute("""SELECT status FROM picho_domains WHERE tenant_id=%s AND id=%s FOR UPDATE""",
                           (tenant_id, str(domain_id)))
            current_domain = cursor.fetchone()
            if current_domain is None:
                return None
            if current_domain["status"] == "verified" and (
                target_site["status"] != "active" or target_site["published_release_id"] is None
            ):
                raise ValueError("verified_domain_target_must_have_live_release")
            cursor.execute("""UPDATE picho_domains SET site_id=%s
                WHERE tenant_id=%s AND id=%s AND status IN ('pending','verified','disabled')
                RETURNING id,tenant_id,site_id,hostname,status""",
                (str(site_id), tenant_id, str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return None
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'customer_domain_reassigned',%s)""",
                (str(domain_id), tenant_id, record["hostname"], actor))
            return record


def disable_customer_domain(tenant_id: str, domain_id: UUID, actor: str) -> dict[str, Any] | None:
    """Disable verified customer routing before allowing a verified domain to be removed."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_domains SET status='disabled'
                WHERE tenant_id=%s AND id=%s AND status='verified'
                RETURNING id,tenant_id,hostname,status""", (tenant_id, str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return None
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'customer_domain_disabled',%s)""",
                (str(domain_id), record["tenant_id"], record["hostname"], actor))
            return record


def delete_disabled_domain(tenant_id: str, domain_id: UUID, actor: str) -> bool:
    """Remove a customer-owned domain only after routing has been disabled."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""DELETE FROM picho_domains
                WHERE tenant_id=%s AND id=%s AND status='disabled'
                RETURNING id,tenant_id,hostname""", (tenant_id, str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return False
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'disabled_domain_deleted',%s)""",
                (str(domain_id), record["tenant_id"], record["hostname"], actor))
            return True


def delete_pending_domain(tenant_id: str, domain_id: UUID, actor: str) -> bool:
    """Delete only an unverified domain owned by the authenticated tenant."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""DELETE FROM picho_domains
                WHERE tenant_id=%s AND id=%s AND status='pending'
                RETURNING id,tenant_id,hostname""", (tenant_id, str(domain_id)))
            record = cursor.fetchone()
            if record is None:
                return False
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'pending_domain_deleted',%s)""",
                (str(domain_id), record["tenant_id"], record["hostname"], actor))
            return True


def admin_delete_domain(domain_id: UUID, actor: str, force: bool = False) -> bool:
    """Operator deletion; verified domains require an explicit force flag."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            if force:
                cursor.execute("""DELETE FROM picho_domains WHERE id=%s
                    RETURNING id,tenant_id,hostname""", (str(domain_id),))
            else:
                cursor.execute("""DELETE FROM picho_domains WHERE id=%s AND status='pending'
                    RETURNING id,tenant_id,hostname""", (str(domain_id),))
            record = cursor.fetchone()
            if record is None:
                return False
            cursor.execute("""INSERT INTO picho_domain_audit
                (domain_id,tenant_id,hostname,action,actor)
                VALUES (%s,%s,%s,'operator_domain_deleted',%s)""",
                (str(domain_id), record["tenant_id"], record["hostname"], actor))
            return True
