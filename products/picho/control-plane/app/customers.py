"""Customer account and tenant-owned site persistence for PH-05."""
from __future__ import annotations
import hashlib, hmac, json, os, re, secrets
from typing import Any
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row

_ITERATIONS = 310_000
_DUMMY_SALT = bytes.fromhex("00112233445566778899aabbccddeeff")
_DUMMY_PASSWORD_HASH = chr(36).join([
    "pbkdf2_sha256", str(_ITERATIONS), _DUMMY_SALT.hex(),
    hashlib.pbkdf2_hmac("sha256", b"picho-dummy-password", _DUMMY_SALT, _ITERATIONS).hex(),
])
_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")

def _connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"), port=int(os.getenv("PGPORT","5432")),
        dbname=os.getenv("PGDATABASE","picho"), user=os.getenv("PGUSER","picho"),
        password=os.getenv("PGPASSWORD",""), connect_timeout=3, row_factory=dict_row)

def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return chr(36).join(["pbkdf2_sha256", str(_ITERATIONS), salt.hex(), digest.hex()])

def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt_hex, digest_hex = encoded.split(chr(36), 3)
        if algorithm != "pbkdf2_sha256": return False
        iteration_count = int(rounds)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        if not 100_000 <= iteration_count <= 1_000_000 or len(salt) != 16 or len(expected) != 32:
            return False
        calculated = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iteration_count)
        return hmac.compare_digest(calculated, expected)
    except (ValueError, TypeError): return False

def create_customer(email: str, password: str, workspace_name: str, workspace_slug: str, hosting_plan_slug: str = "picho-test-shared") -> dict[str, Any]:
    if not _SLUG.fullmatch(workspace_slug): raise ValueError("invalid_workspace_slug")
    customer_id, tenant_id = str(uuid4()), str(uuid4())
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO picho_customers (id,email,password_hash,email_verified_at,account_status) VALUES (%s,%s,%s,NOW(),'active') RETURNING id,email",
                (customer_id, email.strip().lower(), hash_password(password)))
            customer = cursor.fetchone()
            cursor.execute("""INSERT INTO picho_tenants (id,name,slug,hosting_plan_slug)
                VALUES (%s,%s,%s,%s) RETURNING id,name,slug,hosting_plan_slug""",
                (tenant_id, workspace_name.strip(), workspace_slug, hosting_plan_slug))
            tenant = cursor.fetchone()
            cursor.execute("INSERT INTO picho_tenant_memberships (tenant_id,customer_id,role) VALUES (%s,%s,'owner')",
                (tenant_id, customer_id))
    return {"customer_id":str(customer["id"]), "email":customer["email"], "tenant_id":str(tenant["id"]),
        "tenant_name":tenant["name"], "tenant_slug":tenant["slug"], "hosting_plan_slug":tenant["hosting_plan_slug"], "role":"customer"}

def authenticate_customer(email: str, password: str) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT c.id AS customer_id,c.email,c.password_hash,
                c.email_verified_at,c.account_status,t.id AS tenant_id
                FROM picho_customers c JOIN picho_tenant_memberships m ON m.customer_id=c.id
                JOIN picho_tenants t ON t.id=m.tenant_id WHERE LOWER(c.email)=LOWER(%s)
                ORDER BY m.created_at ASC LIMIT 1""", (email.strip(),))
            record = cursor.fetchone()
    if record is None:
        # Match the normal PBKDF2 work so unknown accounts are not immediately
        # distinguishable from accounts with an incorrect password.
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, record["password_hash"]):
        return None
    return {"sub":record["email"], "role":"customer", "tenant_id":str(record["tenant_id"]),
        "customer_id":str(record["customer_id"]), "email_verified":record["email_verified_at"] is not None,
        "account_status":record["account_status"]}

def list_sites(tenant_id: str) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,name,slug,plan,status,created_at FROM picho_sites
                WHERE tenant_id=%s ORDER BY created_at DESC""", (tenant_id,))
            return list(cursor.fetchall())

def create_site(tenant_id: str, name: str, slug: str, plan: str) -> dict[str, Any]:
    if not _SLUG.fullmatch(slug): raise ValueError("invalid_site_slug")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO picho_sites (id,tenant_id,name,slug,plan) VALUES (%s,%s,%s,%s,%s)
                RETURNING id,name,slug,plan,status,created_at""", (str(uuid4()),tenant_id,name.strip(),slug,plan))
            return cursor.fetchone()

def update_site(tenant_id: str, site_id: str, name: str, slug: str, plan: str, actor: str) -> dict[str, Any] | None:
    """Update customer-editable site metadata without changing its lifecycle state."""
    normalized_name = name.strip()
    if not 2 <= len(normalized_name) <= 100:
        raise ValueError("invalid_site_name")
    if not _SLUG.fullmatch(slug):
        raise ValueError("invalid_site_slug")
    if plan not in {"shared", "dedicated"}:
        raise ValueError("invalid_site_plan")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_sites SET name=%s,slug=%s,plan=%s
                WHERE tenant_id=%s AND id=%s
                RETURNING id,name,slug,plan,status,created_at""",
                (normalized_name, slug, plan, tenant_id, site_id))
            record = cursor.fetchone()
            if record is not None:
                cursor.execute("""INSERT INTO picho_site_audit
                    (site_id,tenant_id,action,actor,details)
                    VALUES (%s,%s,'metadata_updated',%s,%s::jsonb)""",
                    (site_id, tenant_id, actor,
                     json.dumps({"name": normalized_name, "slug": slug, "plan": plan})))
            return record


def transition_site_status(tenant_id: str, site_id: str, target_status: str, actor: str) -> str:
    """Suspend an active site or reactivate a suspended site with a published release."""
    if target_status not in {"active", "suspended"}:
        raise ValueError("invalid_site_status_transition")
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,status,published_release_id FROM picho_sites
                WHERE tenant_id=%s AND id=%s FOR UPDATE""", (tenant_id, site_id))
            site = cursor.fetchone()
            if site is None:
                return "not_found"
            if target_status == "suspended":
                if site["status"] != "active":
                    return "invalid_state"
            elif site["status"] != "suspended" or site["published_release_id"] is None:
                return "not_reactivatable"
            cursor.execute("""UPDATE picho_sites SET status=%s
                WHERE tenant_id=%s AND id=%s RETURNING id,status""",
                (target_status, tenant_id, site_id))
            action = "suspended" if target_status == "suspended" else "reactivated"
            cursor.execute("""INSERT INTO picho_site_audit
                (site_id,tenant_id,action,actor)
                VALUES (%s,%s,%s,%s)""", (site_id, tenant_id, action, actor))
            return target_status


def delete_empty_site(tenant_id: str, site_id: str, actor: str) -> str:
    """Delete only a tenant-owned site with no domain, release, or publication dependencies."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id FROM picho_sites
                WHERE tenant_id=%s AND id=%s FOR UPDATE""", (tenant_id, site_id))
            if cursor.fetchone() is None:
                return "not_found"
            cursor.execute("""SELECT
                EXISTS(SELECT 1 FROM picho_domains WHERE tenant_id=%s AND site_id=%s) AS has_domains,
                EXISTS(SELECT 1 FROM picho_site_releases WHERE tenant_id=%s AND site_id=%s) AS has_releases,
                EXISTS(SELECT 1 FROM picho_publication_jobs WHERE tenant_id=%s AND site_id=%s) AS has_jobs""",
                (tenant_id, site_id, tenant_id, site_id, tenant_id, site_id))
            dependencies = cursor.fetchone()
            if any(dependencies.values()):
                return "has_dependencies"
            cursor.execute("DELETE FROM picho_sites WHERE tenant_id=%s AND id=%s",
                           (tenant_id, site_id))
            cursor.execute("""INSERT INTO picho_site_audit
                (site_id,tenant_id,action,actor)
                VALUES (%s,%s,'deleted',%s)""", (site_id, tenant_id, actor))
            return "deleted"


def list_customers() -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT c.id,c.email,c.created_at,c.account_status,c.account_status_updated_at,
                COUNT(DISTINCT m.tenant_id) AS tenant_count
                FROM picho_customers c LEFT JOIN picho_tenant_memberships m ON m.customer_id=c.id
                GROUP BY c.id ORDER BY c.created_at DESC""")
            return list(cursor.fetchall())


def list_tenants() -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT t.id,t.name,t.slug,t.created_at,
                COUNT(DISTINCT m.customer_id) AS customer_count,COUNT(DISTINCT s.id) AS site_count
                FROM picho_tenants t LEFT JOIN picho_tenant_memberships m ON m.tenant_id=t.id
                LEFT JOIN picho_sites s ON s.tenant_id=t.id
                GROUP BY t.id ORDER BY t.created_at DESC""")
            return list(cursor.fetchall())


def list_all_sites() -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT s.id,s.name,s.slug,s.plan,s.status,s.created_at,t.name AS tenant_name,t.slug AS tenant_slug
                FROM picho_sites s JOIN picho_tenants t ON t.id=s.tenant_id
                ORDER BY s.created_at DESC""")
            return list(cursor.fetchall())


def get_workspace(tenant_id: str) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT t.id,t.name,t.slug,t.created_at,t.hosting_plan_slug,
                p.name AS hosting_plan_name,p.cpu_millicores,p.memory_mb,p.storage_gb,p.bandwidth_gb
                FROM picho_tenants t JOIN picho_hosting_plans p ON p.slug=t.hosting_plan_slug
                WHERE t.id=%s""",(tenant_id,))
            return cursor.fetchone()


# PH-10.2 email verification. Only SHA-256 token digests are persisted.
_VERIFICATION_TTL_HOURS = 24

def _verification_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, digest


def _store_verification_token(cursor, customer_id: str) -> str:
    raw, digest = _verification_token()
    cursor.execute("""UPDATE picho_customer_email_verification_tokens
        SET consumed_at=NOW() WHERE customer_id=%s AND consumed_at IS NULL""", (customer_id,))
    cursor.execute("""INSERT INTO picho_customer_email_verification_tokens
        (id,customer_id,token_hash,expires_at)
        VALUES (%s,%s,%s,NOW() + (%s * INTERVAL '1 hour'))""",
        (str(uuid4()), customer_id, digest, _VERIFICATION_TTL_HOURS))
    return raw


def create_customer_pending_verification(
    email: str, password: str, workspace_name: str, workspace_slug: str
) -> tuple[dict[str, Any], str]:
    """Create a pending customer, workspace and one-time verification token atomically."""
    if not _SLUG.fullmatch(workspace_slug):
        raise ValueError("invalid_workspace_slug")
    customer_id, tenant_id = str(uuid4()), str(uuid4())
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO picho_customers (id,email,password_hash)
                VALUES (%s,%s,%s) RETURNING id,email""",
                (customer_id, email.strip().lower(), hash_password(password)))
            customer = cursor.fetchone()
            cursor.execute("""INSERT INTO picho_tenants (id,name,slug)
                VALUES (%s,%s,%s) RETURNING id,name,slug""",
                (tenant_id, workspace_name.strip(), workspace_slug))
            tenant = cursor.fetchone()
            cursor.execute("""INSERT INTO picho_tenant_memberships
                (tenant_id,customer_id,role) VALUES (%s,%s,'owner')""",
                (tenant_id, customer_id))
            raw_token = _store_verification_token(cursor, customer_id)
    return ({"customer_id":str(customer["id"]), "email":customer["email"],
        "tenant_id":str(tenant["id"]), "tenant_name":tenant["name"],
        "tenant_slug":tenant["slug"], "role":"customer"}, raw_token)


def create_pending_customer_verification_for_email(email: str) -> tuple[str, str] | None:
    """Issue a fresh token only for an existing, still-unverified customer."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,email FROM picho_customers
                WHERE LOWER(email)=LOWER(%s) AND email_verified_at IS NULL""", (email.strip(),))
            customer = cursor.fetchone()
            if customer is None:
                return None
            raw_token = _store_verification_token(cursor, str(customer["id"]))
    return customer["email"], raw_token


def verify_customer_email_token(raw_token: str) -> bool:
    """Consume a valid token once and mark its customer email verified atomically."""
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_customer_email_verification_tokens
                SET consumed_at=NOW()
                WHERE token_hash=%s AND consumed_at IS NULL AND expires_at>NOW()
                RETURNING customer_id""", (digest,))
            row = cursor.fetchone()
            if row is None:
                return False
            cursor.execute("""UPDATE picho_customers SET email_verified_at=NOW()
                WHERE id=%s AND email_verified_at IS NULL""", (row["customer_id"],))
            return cursor.rowcount == 1


# PH-12 password recovery. Only token digests are persisted.
_PASSWORD_RESET_TTL_MINUTES = 30


def create_password_reset_for_email(email: str) -> tuple[str, str] | None:
    """Issue a single reset token for a verified, active customer."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id, email FROM picho_customers
                    WHERE LOWER(email)=LOWER(%s)
                      AND email_verified_at IS NOT NULL
                      AND account_status='active'
                    FOR UPDATE""", (email.strip(),)
            )
            customer = cursor.fetchone()
            if customer is None:
                return None
            cursor.execute(
                """UPDATE picho_customer_password_reset_tokens
                      SET consumed_at=NOW()
                    WHERE customer_id=%s AND consumed_at IS NULL""",
                (customer["id"],),
            )
            raw = secrets.token_urlsafe(32)
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            cursor.execute(
                """INSERT INTO picho_customer_password_reset_tokens
                    (id,customer_id,token_hash,expires_at)
                   VALUES (%s,%s,%s,NOW() + (%s * INTERVAL '1 minute'))""",
                (str(uuid4()), customer["id"], digest, _PASSWORD_RESET_TTL_MINUTES),
            )
    return customer["email"], raw


def reset_customer_password(raw_token: str, new_password: str) -> bool:
    """Change credentials, consume all reset tokens and revoke sessions atomically."""
    if not 12 <= len(new_password) <= 256:
        raise ValueError("invalid_customer_password_length")
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,customer_id FROM picho_customer_password_reset_tokens
                    WHERE token_hash=%s AND consumed_at IS NULL AND expires_at>NOW()
                    FOR UPDATE""", (digest,)
            )
            token = cursor.fetchone()
            if token is None:
                return False
            cursor.execute(
                """SELECT email,account_status,email_verified_at FROM picho_customers
                    WHERE id=%s FOR UPDATE""", (token["customer_id"],)
            )
            customer = cursor.fetchone()
            if (customer is None or customer["account_status"] != "active"
                    or customer["email_verified_at"] is None):
                cursor.execute(
                    "UPDATE picho_customer_password_reset_tokens SET consumed_at=NOW() WHERE id=%s",
                    (token["id"],),
                )
                return False
            encoded = hash_password(new_password)
            cursor.execute("UPDATE picho_customers SET password_hash=%s WHERE id=%s",
                           (encoded, token["customer_id"]))
            cursor.execute(
                """UPDATE picho_customer_password_reset_tokens SET consumed_at=NOW()
                    WHERE customer_id=%s AND consumed_at IS NULL""", (token["customer_id"],)
            )
            cursor.execute(
                """UPDATE picho_auth_sessions
                      SET revoked_at=NOW(),revoke_reason='customer_password_reset'
                    WHERE subject=%s AND role='customer'
                      AND revoked_at IS NULL AND expires_at>NOW()""",
                (customer["email"],),
            )
    return True
