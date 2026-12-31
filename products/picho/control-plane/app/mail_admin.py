"""Tenant-scoped mailbox administration foundation for Picho Mail."""
from __future__ import annotations
import hashlib, json, os, re, secrets
from urllib.parse import urlsplit
from typing import Any, Literal, Optional
from uuid import UUID, uuid4
import psycopg
from passlib.hash import sha512_crypt
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row
from app.auth import current_identity

router = APIRouter(tags=["mail"])
DOMAIN = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))+$")
LOCAL = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,63}$")

def connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"),port=int(os.getenv("PGPORT","5432")),
        dbname=os.getenv("PGDATABASE","picho"),user=os.getenv("PGUSER","picho"),
        password=os.getenv("PGPASSWORD",""),connect_timeout=3,row_factory=dict_row)

def hash_password(value: str) -> str:
    # Dovecot-compatible SHA512-CRYPT; plaintext mailbox passwords are never persisted.
    return sha512_crypt.using(rounds=210000).hash(value)

def record(row):
    return {k:(str(v) if isinstance(v,UUID) else v) for k,v in row.items()}

def customer(identity: dict=Depends(current_identity)):
    if identity.get("role")!="customer" or not identity.get("tenant_id"):
        raise HTTPException(403,"customer_account_required")
    return identity

def operator(identity: dict=Depends(current_identity)):
    if identity.get("role")!="operator": raise HTTPException(403,"operator_account_required")
    return identity

def next_domain_name(cur,domain_id):
    cur.execute("SELECT domain_name FROM picho_mail_domains WHERE id=%s",(domain_id,))
    row=cur.fetchone()
    return row["domain_name"] if row else ""

def enqueue_provisioning(cur,tenant_id,action,resource_id,payload,retry_dead=False):
    encoded=json.dumps(payload,sort_keys=True,separators=(",",":"))
    key="picho-mail:"+action+":"+str(resource_id)+":"+hashlib.sha256(encoded.encode()).hexdigest()[:24]
    conflict_sql = """ON CONFLICT(idempotency_key) DO NOTHING"""
    if retry_dead:
        # An explicit domain-delete retry may revive an unfinished pending/dead
        # job. Never steal a live worker lease or replay a succeeded operation.
        conflict_sql = """ON CONFLICT(idempotency_key) DO UPDATE SET
            status='pending',available_at=NOW(),attempts=CASE
                WHEN picho_mail_provisioning_jobs.status='dead' THEN 0
                ELSE picho_mail_provisioning_jobs.attempts END,
            lease_owner=NULL,lease_expires_at=NULL,last_error_code=NULL,
            completed_at=NULL,updated_at=NOW()
            WHERE picho_mail_provisioning_jobs.status IN ('pending','dead')
              OR (picho_mail_provisioning_jobs.status='processing'
                  AND picho_mail_provisioning_jobs.lease_expires_at<=NOW())"""
    cur.execute(f"""INSERT INTO picho_mail_provisioning_jobs
        (id,tenant_id,action,resource_id,idempotency_key,payload)
        VALUES(%s,%s,%s,%s,%s,%s::jsonb) {conflict_sql}""",
        (uuid4(),tenant_id,action,resource_id,key,encoded))

def audit(cur,identity,action,resource,metadata=None):
    cur.execute("INSERT INTO picho_mail_audit_events(id,tenant_id,actor_identifier,action,resource_id,metadata) VALUES(%s,%s,%s,%s,%s,%s::jsonb)",
        (uuid4(),identity["tenant_id"],identity["sub"],action,resource,json.dumps(metadata or {})))

class DomainIn(BaseModel):
    domain_name: str=Field(min_length=3,max_length=253)
class MailboxIn(BaseModel):
    local_part: str=Field(min_length=1,max_length=64)
    password: str=Field(min_length=14,max_length=256)
    quota_bytes: int=Field(default=1073741824,ge=10485760,le=1099511627776)
class PasswordIn(BaseModel):
    password: str=Field(min_length=14,max_length=256)
class QuotaIn(BaseModel):
    quota_bytes: int=Field(ge=10485760,le=1099511627776)
class AliasIn(BaseModel):
    local_part: str=Field(min_length=1,max_length=64)
    destination: str=Field(min_length=3,max_length=254)

@router.post("/api/v1/customer/mail/domains",status_code=201)
def add_domain(req:DomainIn,who=Depends(customer)):
    name=req.domain_name.strip().lower().rstrip(".")
    if not DOMAIN.fullmatch(name): raise HTTPException(422,"invalid_mail_domain")
    try:
        with connect() as db:
            with db.cursor() as c:
                # Reuse the tenant's existing verified website-domain ownership.
                # Mail DNS readiness (MX/SPF/DKIM/DMARC) remains a separate check.
                c.execute(
                    """SELECT 1 FROM picho_domains
                       WHERE tenant_id=%s AND hostname=%s AND status='verified'
                       UNION ALL
                       SELECT 1 FROM picho_domain_connections
                       WHERE tenant_id=%s AND hostname=%s AND status='active'
                       LIMIT 1""",
                    (who["tenant_id"], name, who["tenant_id"], name),
                )
                ownership_verified = c.fetchone() is not None
                initial_status = "verified" if ownership_verified else "pending"
                c.execute(
                    """INSERT INTO picho_mail_domains(id,tenant_id,domain_name,status)
                       VALUES(%s,%s,%s,%s)
                       ON CONFLICT (tenant_id,domain_name) DO NOTHING
                       RETURNING id,domain_name,status,created_at""",
                    (uuid4(), who["tenant_id"], name, initial_status),
                )
                row=c.fetchone()
                if row:
                    audit(c,who,"domain_created",row["id"],
                          {"ownership_source":"verified_hosting_domain" if ownership_verified else "mail_dns_challenge"})
                else:
                    # The Mail inventory GET may already have reconciled this
                    # active NS-managed hosting domain. Activation is idempotent:
                    # return its existing record without resetting DNS/DKIM state.
                    c.execute(
                        """SELECT id,domain_name,status,created_at
                           FROM picho_mail_domains
                           WHERE tenant_id=%s AND domain_name=%s""",
                        (who["tenant_id"], name),
                    )
                    row=c.fetchone()
                    if not row:
                        raise HTTPException(409, "mail_domain_activation_conflict")
                    # A pre-existing pending mail record can predate NS
                    # verification. Once the hosting connection is active,
                    # promote only its ownership status; preserve DNS/DKIM
                    # readiness and all existing mail configuration.
                    if ownership_verified and row["status"] == "pending":
                        c.execute(
                            """UPDATE picho_mail_domains
                               SET status='verified',updated_at=NOW()
                               WHERE id=%s AND tenant_id=%s AND status='pending'
                               RETURNING id,domain_name,status,created_at""",
                            (row["id"], who["tenant_id"]),
                        )
                        promoted=c.fetchone()
                        if promoted:
                            row=promoted
                            audit(c,who,"domain_ownership_verified",row["id"],
                                  {"ownership_source":"verified_hosting_domain"})
                return record(row)
    except psycopg.errors.UniqueViolation as e: raise HTTPException(409,"mail_domain_already_registered") from e

@router.delete("/api/v1/customer/mail/domains/{domain_id}",status_code=202)
def delete_mail_domain(domain_id: UUID, who=Depends(customer)):
    """Delete only this tenant's mail domain and resume any unfinished cleanup."""
    with connect() as db:
        with db.cursor() as c:
            c.execute(
                """SELECT id,domain_name,status FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (domain_id, who["tenant_id"]),
            )
            domain = c.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            first_request = domain["status"] != "deleting"
            if first_request:
                c.execute(
                    """UPDATE picho_mail_domains SET status='deleting',updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s""",
                    (domain_id, who["tenant_id"]),
                )
            # Include mailboxes already marked deleting: their original job may
            # be missing, dead, or waiting behind an earlier failed operation.
            c.execute(
                """SELECT id FROM picho_mailboxes
                   WHERE domain_id=%s AND tenant_id=%s
                     AND status <> 'deleted' FOR UPDATE""",
                (domain_id, who["tenant_id"]),
            )
            mailbox_ids = [row["id"] for row in c.fetchall()]
            for mailbox_id in mailbox_ids:
                c.execute(
                    """UPDATE picho_mailboxes SET status='deleting',updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s AND status <> 'deleted'""",
                    (mailbox_id, who["tenant_id"]),
                )
                if first_request:
                    audit(c, who, "mailbox_deleted", mailbox_id, {"reason": "mail_domain_deleted"})
                enqueue_provisioning(
                    c, who["tenant_id"], "mailbox_delete", mailbox_id, {}, retry_dead=True
                )
            # Keep alias rows until the adapter confirms each alias has been
            # removed from Postfix. Replay a dead create first (same idempotency
            # key), then queue its delete so a late create cannot leave an orphan.
            c.execute(
                """SELECT id,local_part,destination FROM picho_mail_aliases
                   WHERE domain_id=%s AND tenant_id=%s FOR UPDATE""",
                (domain_id, who["tenant_id"]),
            )
            alias_rows = c.fetchall()
            for alias in alias_rows:
                address = alias["local_part"].lower() + "@" + domain["domain_name"]
                alias_payload = {
                    "tenant_id": str(who["tenant_id"]),
                    "domain_id": str(domain_id),
                    "address": address,
                    "destination": alias["destination"],
                }
                enqueue_provisioning(
                    c, who["tenant_id"], "alias_create", alias["id"],
                    alias_payload, retry_dead=True
                )
                enqueue_provisioning(
                    c, who["tenant_id"], "alias_delete", alias["id"],
                    {"address": address}, retry_dead=True
                )
            if first_request:
                audit(c, who, "mail_domain_deletion_requested", domain_id,
                      {"domain_name": domain["domain_name"], "mailboxes_queued": len(mailbox_ids),
                       "aliases_queued": len(alias_rows)})
            enqueue_provisioning(
                c, who["tenant_id"], "domain_delete", domain_id,
                {"domain_name": domain["domain_name"]}, retry_dead=True
            )
    return {"status": "deleting", "domain_name": domain["domain_name"],
            "mailboxes_queued": len(mailbox_ids), "aliases_queued": len(alias_rows),
            "resumed": not first_request}

@router.get("/api/v1/customer/mail/domains")
def domains(who=Depends(customer)):
    """List explicitly enrolled mail domains without mutating mail or hosting state."""
    with connect() as db:
        with db.cursor() as c:
            c.execute(
                """SELECT m.id,m.domain_name,m.status,m.dns_status,m.dns_checked_at,
                          m.dkim_status,m.dns_initial_propagated,
                          COALESCE(b.registration_status,'not_registered') AS registration_status,
                          COALESCE(b.dns_publication_status,'not_started') AS dns_publication_status,
                          m.created_at,m.updated_at
                   FROM picho_mail_domains m
                   LEFT JOIN picho_brevo_sender_domains b
                     ON b.tenant_id=m.tenant_id AND b.mail_domain_id=m.id
                   WHERE m.tenant_id=%s
                   ORDER BY m.created_at DESC""",
                (who["tenant_id"],),
            )
            return [record(x) for x in c.fetchall()]

@router.post("/api/v1/customer/mail/domains/{domain_id}/mailboxes",status_code=201)
def add_mailbox(domain_id:UUID,req:MailboxIn,who=Depends(customer)):
    local=req.local_part.strip().lower()
    if not LOCAL.fullmatch(local): raise HTTPException(422,"invalid_mailbox_local_part")
    with connect() as db:
        with db.cursor() as c:
            c.execute(
                """SELECT m.id,m.status,m.dns_status,
                          COALESCE(b.registration_status,'not_registered') AS registration_status,
                          COALESCE(b.dns_publication_status,'not_started') AS dns_publication_status
                   FROM picho_mail_domains m
                   LEFT JOIN picho_brevo_sender_domains b
                     ON b.tenant_id=m.tenant_id AND b.mail_domain_id=m.id
                   WHERE m.id=%s AND m.tenant_id=%s FOR UPDATE OF m""",
                (domain_id,who["tenant_id"]),
            )
            domain=c.fetchone()
            if not domain: raise HTTPException(404,"mail_domain_not_found")
            if domain["status"] not in ("verified","active"): raise HTTPException(409,"mail_domain_not_ready")
            if domain["dns_status"]!="verified": raise HTTPException(409,"mail_domain_dns_not_ready")
            if domain["registration_status"]!="registered": raise HTTPException(409,"mail_domain_brevo_not_registered")
            if domain["dns_publication_status"]!="prepared": raise HTTPException(409,"mail_domain_brevo_dns_not_published")
            c.execute("SELECT 1 FROM picho_mail_aliases WHERE domain_id=%s AND local_part=%s",(domain_id,local))
            if c.fetchone(): raise HTTPException(409,"mail_address_already_exists")
            try:
                hash_password_value=hash_password(req.password)
                c.execute("""INSERT INTO picho_mailboxes(id,tenant_id,domain_id,local_part,password_hash,quota_bytes)
                    VALUES(%s,%s,%s,%s,%s,%s) RETURNING id,domain_id,local_part,quota_bytes,status,created_at""",
                    (uuid4(),who["tenant_id"],domain_id,local,hash_password_value,req.quota_bytes))
            except psycopg.errors.UniqueViolation as e: raise HTTPException(409,"mailbox_already_exists") from e
            row=c.fetchone(); audit(c,who,"mailbox_created",row["id"],{"local_part":local,"quota_bytes":req.quota_bytes})
            enqueue_provisioning(c,who["tenant_id"],"mailbox_create",row["id"],{
                "tenant_id":str(who["tenant_id"]),"domain_id":str(domain_id),
                "email":local+"@"+next_domain_name(c,domain_id),
                "password_hash":hash_password_value,"quota_bytes":req.quota_bytes})
            return record(row)

@router.get("/api/v1/customer/mail/mailboxes")
def mailboxes(who=Depends(customer)):
    with connect() as db:
        with db.cursor() as c:
            c.execute("""SELECT b.id,b.domain_id,d.domain_name,b.local_part,b.quota_bytes,b.status,b.created_at,b.updated_at
                FROM picho_mailboxes b JOIN picho_mail_domains d ON d.id=b.domain_id
                WHERE b.tenant_id=%s AND b.status NOT IN ('deleted','deleting') ORDER BY d.domain_name,b.local_part""",(who["tenant_id"],))
            return [record(x) for x in c.fetchall()]

@router.patch("/api/v1/customer/mail/mailboxes/{mailbox_id}/password")
def change_password(mailbox_id:UUID,req:PasswordIn,who=Depends(customer)):
    with connect() as db:
        with db.cursor() as c:
            password_hash=hash_password(req.password)
            c.execute("UPDATE picho_mailboxes SET password_hash=%s,updated_at=NOW() WHERE id=%s AND tenant_id=%s AND status='active' RETURNING id",
                (password_hash,mailbox_id,who["tenant_id"]))
            row=c.fetchone()
            if not row: raise HTTPException(404,"active_mailbox_not_found")
            audit(c,who,"mailbox_password_changed",row["id"])
            enqueue_provisioning(c,who["tenant_id"],"mailbox_password_change",row["id"],{"password_hash":password_hash})
    return {"status":"updated"}

@router.patch("/api/v1/customer/mail/mailboxes/{mailbox_id}/quota")
def change_quota(mailbox_id:UUID,req:QuotaIn,who=Depends(customer)):
    with connect() as db:
        with db.cursor() as c:
            c.execute("UPDATE picho_mailboxes SET quota_bytes=%s,updated_at=NOW() WHERE id=%s AND tenant_id=%s AND status NOT IN ('deleted','deleting') RETURNING id",
                (req.quota_bytes,mailbox_id,who["tenant_id"]))
            row=c.fetchone()
            if not row: raise HTTPException(404,"mailbox_not_found")
            audit(c,who,"mailbox_quota_changed",row["id"],{"quota_bytes":req.quota_bytes})
            enqueue_provisioning(c,who["tenant_id"],"mailbox_quota_change",row["id"],{"quota_bytes":req.quota_bytes})
    return {"status":"updated"}

@router.post("/api/v1/customer/mail/mailboxes/{mailbox_id}/{action}")
def mailbox_action(mailbox_id:UUID,action:str,who=Depends(customer)):
    if action not in ("suspend","reactivate"): raise HTTPException(404,"action_not_found")
    status="suspended" if action=="suspend" else "active"
    audit_action="mailbox_suspended" if action=="suspend" else "mailbox_reactivated"
    with connect() as db:
        with db.cursor() as c:
            transition="suspending" if status=="suspended" else "reactivating"
            c.execute("UPDATE picho_mailboxes SET status=%s,updated_at=NOW() WHERE id=%s AND tenant_id=%s AND status NOT IN ('deleted','deleting') RETURNING id",
                (transition,mailbox_id,who["tenant_id"]))
            row=c.fetchone()
            if not row: raise HTTPException(404,"mailbox_not_found")
            audit(c,who,audit_action,row["id"])
            enqueue_provisioning(c,who["tenant_id"],"mailbox_"+("suspend" if status=="suspended" else "reactivate"),row["id"],{})
    return {"status":status}

@router.delete("/api/v1/customer/mail/mailboxes/{mailbox_id}",status_code=204)
def delete_mailbox(mailbox_id:UUID,who=Depends(customer)):
    with connect() as db:
        with db.cursor() as c:
            c.execute("UPDATE picho_mailboxes SET status='deleting',updated_at=NOW() WHERE id=%s AND tenant_id=%s AND status NOT IN ('deleted','deleting') RETURNING id",(mailbox_id,who["tenant_id"]))
            row=c.fetchone()
            if not row: raise HTTPException(404,"mailbox_not_found")
            audit(c,who,"mailbox_deleted",row["id"])
            enqueue_provisioning(c,who["tenant_id"],"mailbox_delete",row["id"],{})
    return None

@router.post("/api/v1/customer/mail/domains/{domain_id}/aliases",status_code=201)
def add_alias(domain_id:UUID,req:AliasIn,who=Depends(customer)):
    local=req.local_part.strip().lower(); dest=req.destination.strip().lower()
    if "@" not in dest:
        raise HTTPException(422,"invalid_mail_alias")
    dest_local,dest_domain=dest.rsplit("@",1)
    if not LOCAL.fullmatch(local) or not LOCAL.fullmatch(dest_local) or not DOMAIN.fullmatch(dest_domain):
        raise HTTPException(422,"invalid_mail_alias")
    with connect() as db:
        with db.cursor() as c:
            c.execute("SELECT status,dns_status FROM picho_mail_domains WHERE id=%s AND tenant_id=%s FOR UPDATE",(domain_id,who["tenant_id"]))
            d=c.fetchone()
            if not d: raise HTTPException(404,"mail_domain_not_found")
            if d["status"] not in ("verified","active"): raise HTTPException(409,"mail_domain_not_ready")
            if d["dns_status"]!="verified": raise HTTPException(409,"mail_domain_dns_not_ready")
            c.execute("SELECT 1 FROM picho_mailboxes WHERE domain_id=%s AND local_part=%s AND status NOT IN ('deleted','deleting')",(domain_id,local))
            if c.fetchone(): raise HTTPException(409,"mail_address_already_exists")
            try:
                c.execute("INSERT INTO picho_mail_aliases(id,tenant_id,domain_id,local_part,destination) VALUES(%s,%s,%s,%s,%s) RETURNING id,domain_id,local_part,destination,status,created_at",
                    (uuid4(),who["tenant_id"],domain_id,local,dest))
            except psycopg.errors.UniqueViolation as e:
                raise HTTPException(409,"mail_alias_already_exists") from e
            row=c.fetchone(); audit(c,who,"alias_created",row["id"],{"local_part":local})
            enqueue_provisioning(c,who["tenant_id"],"alias_create",row["id"],{
                "tenant_id":str(who["tenant_id"]),"domain_id":str(domain_id),
                "address":local+"@"+next_domain_name(c,domain_id),"destination":dest})
            return record(row)

@router.get("/api/v1/customer/mail/aliases")
def aliases(who=Depends(customer)):
    with connect() as db:
        with db.cursor() as c:
            c.execute("""SELECT a.id,a.domain_id,d.domain_name,a.local_part,a.destination,a.status,a.created_at
                FROM picho_mail_aliases a JOIN picho_mail_domains d ON d.id=a.domain_id WHERE a.tenant_id=%s
                ORDER BY d.domain_name,a.local_part""",(who["tenant_id"],))
            return [record(x) for x in c.fetchall()]

@router.get("/api/v1/admin/mail/overview")
def admin_overview(who=Depends(operator)):
    with connect() as db:
        with db.cursor() as c:
            c.execute("""SELECT
                (SELECT COUNT(*) FROM picho_mail_domains) domains,
                (SELECT COUNT(*) FROM picho_mailboxes WHERE status NOT IN ('deleted','deleting')) mailboxes,
                (SELECT COUNT(*) FROM picho_mailboxes WHERE status='suspended') suspended_mailboxes,
                (SELECT COUNT(*) FROM picho_mail_provisioning_jobs WHERE status='pending') pending_jobs,
                (SELECT COUNT(*) FROM picho_mail_provisioning_jobs WHERE status='processing') processing_jobs,
                (SELECT COUNT(*) FROM picho_mail_provisioning_jobs WHERE status='dead') dead_jobs""")
            return {**c.fetchone(),"provisioning_enabled":bool(os.getenv("PICHO_MAIL_PROVISIONER_URL") and os.getenv("PICHO_MAIL_PROVISIONER_TOKEN"))}

@router.get("/api/v1/admin/mail/audit")
def admin_audit(limit:int=100,who=Depends(operator)):
    if not 1<=limit<=200: raise HTTPException(422,"invalid_limit")
    with connect() as db:
        with db.cursor() as c:
            c.execute("SELECT id,tenant_id,actor_identifier,action,resource_id,metadata,occurred_at FROM picho_mail_audit_events ORDER BY occurred_at DESC LIMIT %s",(limit,))
            return [record(x) for x in c.fetchall()]


@router.get("/api/v1/admin/mail/provisioning-jobs")
def admin_provisioning_jobs(limit:int=100,who=Depends(operator)):
    if not 1<=limit<=200: raise HTTPException(422,"invalid_limit")
    with connect() as db:
        with db.cursor() as c:
            c.execute("""SELECT id,tenant_id,action,resource_id,status,attempts,last_error_code,
                created_at,updated_at,completed_at FROM picho_mail_provisioning_jobs
                ORDER BY created_at DESC LIMIT %s""",(limit,))
            return [record(x) for x in c.fetchall()]

@router.get("/api/v1/admin/mail/domains")
def admin_mail_domains(limit:int=100,who=Depends(operator)):
    if not 1<=limit<=200: raise HTTPException(422,"invalid_limit")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""SELECT d.id,d.tenant_id,t.name AS tenant_name,d.domain_name,d.status,
                d.dns_status,d.dns_checked_at,d.dkim_status,d.created_at,d.updated_at
                FROM picho_mail_domains d JOIN picho_tenants t ON t.id=d.tenant_id
                ORDER BY d.created_at DESC LIMIT %s""",(limit,))
            return [record(x) for x in cur.fetchall()]

@router.get("/api/v1/admin/mail/mailboxes")
def admin_mailboxes(limit:int=100,who=Depends(operator)):
    if not 1<=limit<=200: raise HTTPException(422,"invalid_limit")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""SELECT b.id,b.tenant_id,t.name AS tenant_name,d.domain_name,b.local_part,
                b.quota_bytes,b.status,b.created_at,b.updated_at
                FROM picho_mailboxes b JOIN picho_mail_domains d ON d.id=b.domain_id
                JOIN picho_tenants t ON t.id=b.tenant_id
                WHERE b.status NOT IN ('deleted','deleting')
                ORDER BY b.created_at DESC LIMIT %s""",(limit,))
            return [record(x) for x in cur.fetchall()]

@router.post("/api/v1/admin/mail/mailboxes/{mailbox_id}/{action}")
def admin_mailbox_action(mailbox_id:UUID,action:str,who=Depends(operator)):
    if action not in ("suspend","reactivate"): raise HTTPException(404,"action_not_found")
    transition="suspending" if action=="suspend" else "reactivating"
    target="suspended" if action=="suspend" else "active"
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""UPDATE picho_mailboxes SET status=%s,updated_at=NOW()
                WHERE id=%s AND status NOT IN ('deleted','deleting') RETURNING id,tenant_id""",
                (transition,mailbox_id))
            row=cur.fetchone()
            if not row: raise HTTPException(404,"mailbox_not_found")
            audit_identity={"tenant_id":row["tenant_id"],"sub":who["sub"]}
            audit(cur,audit_identity,"mailbox_suspended" if action=="suspend" else "mailbox_reactivated",row["id"])
            enqueue_provisioning(cur,row["tenant_id"],"mailbox_suspend" if action=="suspend" else "mailbox_reactivate",row["id"],{})
    return {"status":transition,"requested_status":target}

@router.post("/api/v1/admin/mail/provisioning-jobs/{job_id}/retry")
def admin_retry_mail_job(job_id:UUID,who=Depends(operator)):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""UPDATE picho_mail_provisioning_jobs SET status='pending',attempts=0,
                available_at=NOW(),lease_owner=NULL,lease_expires_at=NULL,last_error_code=NULL,
                completed_at=NULL,updated_at=NOW() WHERE id=%s AND status='dead'
                RETURNING id,status,action,resource_id,tenant_id""",(job_id,))
            row=cur.fetchone()
            if not row: raise HTTPException(409,"mail_job_not_dead_or_not_found")
            if row["action"]=="domain_dkim_configure":
                cur.execute("UPDATE picho_mail_domains SET dkim_status='queued',updated_at=NOW() WHERE id=%s AND tenant_id=%s",
                    (row["resource_id"],row["tenant_id"]))
            audit(cur,{"tenant_id":row["tenant_id"],"sub":who["sub"]},
                "mail_provisioning_retried",row["resource_id"],{"job_id":str(row["id"])})
            return record(row)

def configured_webmail_url() -> str | None:
    if os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").lower() != "true":
        return None
    hostname = os.getenv("PICHO_WEBMAIL_HOSTNAME", "").strip().lower().rstrip(".")
    raw_url = os.getenv("PICHO_WEBMAIL_URL", "").strip()
    try:
        parsed = urlsplit(raw_url)
        if (
            not DOMAIN.fullmatch(hostname)
            or parsed.scheme != "https"
            or parsed.hostname != hostname
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            return None
    except ValueError:
        return None
    return "https://" + hostname


@router.get("/api/v1/customer/mail/settings")
def customer_mail_settings(who=Depends(customer)):
    enabled = os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").lower() == "true"
    mail_hostname = os.getenv("PICHO_MAIL_HOSTNAME") if enabled else None
    webmail_url = configured_webmail_url()
    return {
        "imap_host":mail_hostname,
        "imap_port":993,
        "imap_security":"SSL/TLS",
        "smtp_host":mail_hostname,
        "smtp_port":587,
        "smtp_security":"STARTTLS",
        "webmail_url":webmail_url,
        "webmail_configured":webmail_url is not None,
        "service_configured":enabled and bool(mail_hostname),
    }

@router.post("/api/v1/admin/mail/domains/{domain_id}/{action}")
def admin_mail_domain_action(domain_id:UUID,action:str,who=Depends(operator)):
    if action not in ("suspend","reactivate"): raise HTTPException(404,"action_not_found")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("SELECT id,tenant_id,status FROM picho_mail_domains WHERE id=%s FOR UPDATE",(domain_id,))
            domain=cur.fetchone()
            if not domain: raise HTTPException(404,"mail_domain_not_found")
            if action=="suspend":
                cur.execute("UPDATE picho_mail_domains SET status='suspended',updated_at=NOW() WHERE id=%s",(domain_id,))
                cur.execute("""SELECT id FROM picho_mailboxes WHERE domain_id=%s
                    AND status NOT IN ('deleted','deleting','suspended','suspending') FOR UPDATE""",(domain_id,))
                mailboxes=cur.fetchall()
                for mailbox in mailboxes:
                    cur.execute("UPDATE picho_mailboxes SET status='suspending',updated_at=NOW() WHERE id=%s",(mailbox["id"],))
                    enqueue_provisioning(cur,domain["tenant_id"],"mailbox_suspend",mailbox["id"],{})
                    audit(cur,{"tenant_id":domain["tenant_id"],"sub":who["sub"]},
                        "mailbox_suspended",mailbox["id"],{"reason":"domain_suspended"})
                audit(cur,{"tenant_id":domain["tenant_id"],"sub":who["sub"]},"domain_suspended",domain_id)
                return {"status":"suspended","mailboxes_queued":len(mailboxes)}
            if domain["status"]!="suspended":
                raise HTTPException(409,"mail_domain_not_suspended")
            cur.execute("SELECT dns_status FROM picho_mail_domains WHERE id=%s",(domain_id,))
            dns_state=cur.fetchone()["dns_status"]
            if dns_state!="verified":
                raise HTTPException(409,"mail_domain_dns_not_ready")
            cur.execute("UPDATE picho_mail_domains SET status='verified',updated_at=NOW() WHERE id=%s",(domain_id,))
            cur.execute("""SELECT id FROM picho_mailboxes WHERE domain_id=%s AND status IN ('suspended','suspending','provisioning') FOR UPDATE""",(domain_id,))
            mailboxes=cur.fetchall()
            for mailbox in mailboxes:
                cur.execute("UPDATE picho_mailboxes SET status='reactivating',updated_at=NOW() WHERE id=%s",(mailbox["id"],))
                enqueue_provisioning(cur,domain["tenant_id"],"mailbox_reactivate",mailbox["id"],{})
                audit(cur,{"tenant_id":domain["tenant_id"],"sub":who["sub"]},
                    "mailbox_reactivated",mailbox["id"],{"reason":"domain_reactivated"})
            audit(cur,{"tenant_id":domain["tenant_id"],"sub":who["sub"]},"domain_reactivated",domain_id)
            return {"status":"verified","mailboxes_queued":len(mailboxes)}


class AbuseReportIn(BaseModel):
    domain_id: Optional[UUID] = None
    mailbox_id: Optional[UUID] = None
    source: Literal["provider_feedback_loop", "customer_report", "operator_report", "external_provider"]
    category: Literal["spam", "phishing", "malware", "spoofing", "abuse", "delivery", "other"]
    provider_reference: Optional[str] = Field(default=None, min_length=1, max_length=255)
    recipient_address: Optional[str] = Field(default=None, max_length=254)
    summary: str = Field(min_length=1, max_length=1000)


class AbuseReportUpdate(BaseModel):
    status: Literal["investigating", "actioned", "dismissed"]
    resolution_note: Optional[str] = Field(default=None, max_length=1000)


@router.post("/api/v1/admin/mail/complaints", status_code=201)
def create_mail_complaint(req: AbuseReportIn, who=Depends(operator)):
    if req.domain_id is None and req.mailbox_id is None:
        raise HTTPException(422, "mail_complaint_target_required")
    summary = req.summary.strip()
    if not summary:
        raise HTTPException(422, "mail_complaint_summary_required")
    provider_reference = (req.provider_reference or "").strip() or None
    recipient_address = (req.recipient_address or "").strip().lower() or None
    with connect() as db:
        with db.cursor() as cur:
            tenant_id = None
            if req.domain_id is not None:
                cur.execute("SELECT tenant_id FROM picho_mail_domains WHERE id=%s", (req.domain_id,))
                domain = cur.fetchone()
                if not domain:
                    raise HTTPException(404, "mail_complaint_domain_not_found")
                tenant_id = domain["tenant_id"]
            if req.mailbox_id is not None:
                cur.execute("SELECT tenant_id,domain_id FROM picho_mailboxes WHERE id=%s", (req.mailbox_id,))
                mailbox = cur.fetchone()
                if not mailbox:
                    raise HTTPException(404, "mail_complaint_mailbox_not_found")
                if tenant_id is not None and (tenant_id != mailbox["tenant_id"] or req.domain_id != mailbox["domain_id"]):
                    raise HTTPException(422, "mail_complaint_target_mismatch")
                tenant_id = mailbox["tenant_id"]
            report_id = uuid4()
            try:
                cur.execute(
                    """INSERT INTO picho_mail_abuse_reports
                       (id,tenant_id,domain_id,mailbox_id,source,category,provider_reference,
                        recipient_address,summary,created_by,updated_by)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING id,tenant_id,domain_id,mailbox_id,source,category,
                                 provider_reference,recipient_address,summary,status,created_at""",
                    (report_id, tenant_id, req.domain_id, req.mailbox_id, req.source,
                     req.category, provider_reference, recipient_address,
                     summary, who["sub"], who["sub"]),
                )
            except psycopg.errors.UniqueViolation as exc:
                raise HTTPException(409, "mail_complaint_provider_reference_exists") from exc
            row = cur.fetchone()
            audit(cur, {"tenant_id": tenant_id, "sub": who["sub"]},
                  "mail_abuse_reported", report_id,
                  {"source": req.source, "category": req.category})
            return record(row)


@router.get("/api/v1/admin/mail/complaints")
def list_mail_complaints(status: Optional[str] = None, limit: int = 100, who=Depends(operator)):
    if not 1 <= limit <= 200:
        raise HTTPException(422, "invalid_limit")
    allowed = {"new", "investigating", "actioned", "dismissed"}
    if status is not None and status not in allowed:
        raise HTTPException(422, "invalid_complaint_status")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT r.id,r.tenant_id,t.name AS tenant_name,r.domain_id,d.domain_name,
                          r.mailbox_id,b.local_part,r.source,r.category,r.provider_reference,
                          r.recipient_address,r.summary,r.status,r.resolution_note,
                          r.created_by,r.updated_by,r.created_at,r.updated_at
                   FROM picho_mail_abuse_reports r
                   JOIN picho_tenants t ON t.id=r.tenant_id
                   LEFT JOIN picho_mail_domains d ON d.id=r.domain_id
                   LEFT JOIN picho_mailboxes b ON b.id=r.mailbox_id
                   WHERE (%s::text IS NULL OR r.status=%s)
                   ORDER BY r.created_at DESC LIMIT %s""",
                (status, status, limit),
            )
            return [record(row) for row in cur.fetchall()]


@router.patch("/api/v1/admin/mail/complaints/{report_id}")
def update_mail_complaint(report_id: UUID, req: AbuseReportUpdate, who=Depends(operator)):
    if req.status in ("actioned", "dismissed") and not (req.resolution_note or "").strip():
        raise HTTPException(422, "complaint_resolution_note_required")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_abuse_reports
                   SET status=%s,resolution_note=%s,updated_by=%s,updated_at=NOW()
                   WHERE id=%s AND status IN ('new','investigating')
                   RETURNING id,tenant_id,status,category""",
                (req.status, (req.resolution_note or "").strip() or None,
                 who["sub"], report_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "open_mail_complaint_not_found")
            audit(cur, {"tenant_id": row["tenant_id"], "sub": who["sub"]},
                  "mail_abuse_report_updated", row["id"],
                  {"status": req.status, "category": row["category"]})
            return record(row)


@router.get("/api/v1/admin/mail/operations/alerts")
def list_mail_operations_alerts(status: Optional[str] = None, limit: int = 100, who=Depends(operator)):
    if not 1 <= limit <= 200:
        raise HTTPException(422, "invalid_limit")
    allowed = {"open", "acknowledged", "resolved"}
    if status is not None and status not in allowed:
        raise HTTPException(422, "invalid_alert_status")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,alert_key,severity,title,details,status,notification_status,
                          notification_attempts,last_error_code,occurrence_count,
                          first_seen_at,last_seen_at,acknowledged_by,acknowledged_at,
                          notification_retried_by,notification_retried_at,
                          resolved_at,created_at,updated_at
                   FROM picho_mail_ops_alerts
                   WHERE (%s::text IS NULL OR status=%s)
                   ORDER BY CASE severity WHEN 'critical' THEN 0 ELSE 1 END,
                            last_seen_at DESC LIMIT %s""",
                (status, status, limit),
            )
            return [record(row) for row in cur.fetchall()]


@router.post("/api/v1/admin/mail/operations/alerts/{alert_id}/acknowledge")
def acknowledge_mail_operations_alert(alert_id: UUID, who=Depends(operator)):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_ops_alerts
                   SET status='acknowledged',acknowledged_by=%s,acknowledged_at=NOW(),
                       updated_at=NOW()
                   WHERE id=%s AND status='open'
                   RETURNING id,alert_key,status,acknowledged_by,acknowledged_at""",
                (who["sub"], alert_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(409, "open_mail_alert_not_found")
            # Alert audit records are tenantless operational events; retain them in
            # the alert row instead of fabricating a tenant identity.
            return record(row)


@router.post("/api/v1/admin/mail/operations/alerts/{alert_id}/retry-notification")
def retry_mail_operations_alert_notification(alert_id: UUID, who=Depends(operator)):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_ops_alerts
                   SET notification_status='pending',notification_attempts=0,
                       notification_available_at=NOW(),notification_locked_at=NULL,
                       last_error_code=NULL,notification_retried_by=%s,
                       notification_retried_at=NOW(),updated_at=NOW()
                   WHERE id=%s AND notification_status='dead' AND status<>'resolved'
                   RETURNING id,alert_key,notification_status,notification_retried_by,notification_retried_at""",
                (who["sub"], alert_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(409, "mail_alert_notification_not_dead_or_resolved")
            return record(row)
