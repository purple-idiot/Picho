"""Durable adapter worker for external Picho Mail infrastructure.

The worker never opens the Docker socket or executes shell commands. It sends
idempotent, authenticated lifecycle requests to a separately operated mail
provisioner. Until that adapter is configured, jobs remain safely queued.
"""
from __future__ import annotations
import base64, hashlib, hmac, json, os, socket, time, urllib.error, urllib.request
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row

ACTIONS = {
    "mailbox_create": ("POST", "/v1/mailboxes"),
    "mailbox_password_change": ("PATCH", "/v1/mailboxes/{resource_id}/password"),
    "mailbox_quota_change": ("PATCH", "/v1/mailboxes/{resource_id}/quota"),
    "mailbox_suspend": ("POST", "/v1/mailboxes/{resource_id}/suspend"),
    "mailbox_reactivate": ("POST", "/v1/mailboxes/{resource_id}/reactivate"),
    "mailbox_delete": ("DELETE", "/v1/mailboxes/{resource_id}"),
    "alias_create": ("POST", "/v1/aliases"),
    "alias_delete": ("DELETE", "/v1/aliases/{resource_id}"),
    "domain_dkim_configure": ("POST", "/v1/domains/{resource_id}/dkim"),
    "domain_delete": ("DELETE", "/v1/domains/{resource_id}"),
}

def connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"),
        port=int(os.getenv("PGPORT","5432")),dbname=os.getenv("PGDATABASE","picho"),
        user=os.getenv("PGUSER","picho"),password=os.getenv("PGPASSWORD",""),
        connect_timeout=5,row_factory=dict_row)

def claim_job(worker_id: str):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""
              WITH candidate AS (
                SELECT j.id FROM picho_mail_provisioning_jobs j
                WHERE ((j.status='pending' AND j.available_at<=NOW())
                   OR (j.status='processing' AND j.lease_expires_at<NOW()))
                  AND NOT EXISTS (
                    SELECT 1 FROM picho_mail_provisioning_jobs prior
                    WHERE prior.tenant_id=j.tenant_id AND prior.resource_id=j.resource_id
                      AND prior.created_at<j.created_at AND prior.status<>'succeeded'
                      AND NOT (
                        (j.action='domain_delete' AND prior.action='domain_dkim_configure'
                         AND prior.status='dead')
                        OR (j.action='mailbox_delete' AND prior.action='mailbox_create'
                            AND prior.status IN ('pending','dead')
                            AND (prior.last_error_code IS NULL
                                 OR prior.last_error_code='mail_provisioner_not_configured'))
                        OR (j.action='alias_delete' AND prior.action='alias_create'
                            AND prior.status IN ('pending','dead')
                            AND (prior.last_error_code IS NULL
                                 OR prior.last_error_code='mail_provisioner_not_configured'))
                      )
                  ) AND NOT (
                    j.action='domain_delete' AND (
                      EXISTS (SELECT 1 FROM picho_mailboxes mb
                        WHERE mb.domain_id=j.resource_id AND mb.tenant_id=j.tenant_id
                          AND mb.status<>'deleted')
                      OR EXISTS (SELECT 1 FROM picho_mail_aliases a
                        WHERE a.domain_id=j.resource_id AND a.tenant_id=j.tenant_id)
                    )
                  )
                ORDER BY j.available_at,j.created_at
                FOR UPDATE OF j SKIP LOCKED LIMIT 1
              )
              UPDATE picho_mail_provisioning_jobs j
              SET status='processing',lease_owner=%s,
                  lease_expires_at=NOW()+INTERVAL '60 seconds',
                  attempts=attempts+1,updated_at=NOW()
              FROM candidate c WHERE j.id=c.id
              RETURNING j.*
            """,(worker_id,))
            return cur.fetchone()

def enrich_job_payload(job):
    """Attach only server-derived identity needed by adapter delete calls."""
    action=job["action"]
    if action not in ("mailbox_suspend", "mailbox_reactivate", "mailbox_delete", "alias_delete"):
        return job
    with connect() as db:
        with db.cursor() as cur:
            if action == "alias_delete":
                cur.execute("""SELECT lower(a.local_part || '@' || d.domain_name) AS address
                    FROM picho_mail_aliases a
                    JOIN picho_mail_domains d ON d.id=a.domain_id AND d.tenant_id=a.tenant_id
                    WHERE a.id=%s AND a.tenant_id=%s""", (job["resource_id"], job["tenant_id"]))
                row=cur.fetchone()
                error_code="mail_alias_context_not_found"
            else:
                cur.execute("""SELECT lower(b.local_part || '@' || d.domain_name) AS email,
                    lower(b.local_part) AS local_part, lower(d.domain_name) AS domain_name,
                    b.quota_bytes
                    FROM picho_mailboxes b
                    JOIN picho_mail_domains d ON d.id=b.domain_id AND d.tenant_id=b.tenant_id
                    WHERE b.id=%s AND b.tenant_id=%s""", (job["resource_id"], job["tenant_id"]))
                row=cur.fetchone()
                error_code="mailbox_context_not_found"
    if not row:
        raise RuntimeError(error_code)
    enriched=dict(job)
    enriched["payload"]={**dict(job["payload"]),**dict(row)}
    return enriched


def delete_resource_was_never_provisioned(job, create_action):
    """Skip adapter DELETE only when the matching CREATE provably never reached it."""
    adapter_configured = (
        bool(os.getenv("PICHO_MAIL_PROVISIONER_URL", "").strip())
        and len(os.getenv("PICHO_MAIL_PROVISIONER_TOKEN", "")) >= 32
    )
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,status,last_error_code FROM picho_mail_provisioning_jobs
                   WHERE tenant_id=%s AND resource_id=%s AND action=%s
                   ORDER BY created_at DESC LIMIT 1""",
                (job["tenant_id"], job["resource_id"], create_action),
            )
            row=cur.fetchone()
    if not row:
        return False
    if row["status"] == "succeeded":
        return False
    if row["status"] == "processing":
        raise RuntimeError("mail_create_not_completed")
    if row["status"] not in ("pending", "dead"):
        return False
    if row.get("last_error_code") not in (None, "mail_provisioner_not_configured"):
        return False
    if adapter_configured and row["status"] == "pending":
        raise RuntimeError("mail_create_not_completed")

    # No adapter request was ever possible. Cancel the queued CREATE so it
    # cannot run after this deletion and recreate the resource.
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_provisioning_jobs
                   SET status='succeeded',lease_owner=NULL,lease_expires_at=NULL,
                       last_error_code=NULL,completed_at=NOW(),updated_at=NOW()
                   WHERE id=%s AND status IN ('pending','dead')""",
                (row["id"],),
            )
    return True


def adapter_request(job):
    job = enrich_job_payload(job)
    base=os.getenv("PICHO_MAIL_PROVISIONER_URL","").rstrip("/")
    token=os.getenv("PICHO_MAIL_PROVISIONER_TOKEN","")
    if not base or len(token) < 32:
        raise RuntimeError("mail_provisioner_not_configured")
    parsed=urlsplit(base)
    # Universal private adapter: never route provisioning through a customer domain.
    if (parsed.scheme != "http" or parsed.hostname != "mail-adapter"
            or parsed.port not in (None, 8443) or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("",)
            or any(ch.isspace() for ch in base)):
        raise RuntimeError("mail_provisioner_url_must_be_internal_adapter")
    method,path=ACTIONS[job["action"]]
    path=path.replace("{resource_id}",str(job["resource_id"]))
    payload=dict(job["payload"])
    if job["action"]=="domain_dkim_configure":
        encoded_key=os.getenv("PICHO_MAIL_DKIM_ENCRYPTION_KEY","")
        key=base64.urlsafe_b64decode(encoded_key+"="*((4-len(encoded_key)%4)%4))
        if len(key)!=32:
            raise RuntimeError("mail_dkim_encryption_key_not_configured")
        nonce=base64.b64decode(payload.pop("private_key_nonce"))
        ciphertext=base64.b64decode(payload.pop("private_key_ciphertext"))
        payload["private_key_pem"]=AESGCM(key).decrypt(
            nonce,ciphertext,payload["domain_name"].encode()).decode("utf-8")
    body=json.dumps(payload,separators=(",",":"),sort_keys=True).encode()
    timestamp=str(int(time.time()))
    signature=hmac.new(token.encode(),timestamp.encode()+b"\n"+method.encode()+b"\n"+path.encode()+b"\n"+body,hashlib.sha256).hexdigest()
    request=urllib.request.Request(base+path,data=body,
        method=method,headers={"Authorization":"Bearer "+token,
        "Content-Type":"application/json","Idempotency-Key":job["idempotency_key"],
        "X-Picho-Timestamp":timestamp,"X-Picho-Signature":signature})
    try:
        with urllib.request.urlopen(request,timeout=15) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("mail_provisioner_http_"+str(response.status))
            return response.read(4096)
    except urllib.error.HTTPError as exc:
        # A repeated DELETE is complete when the adapter confirms the resource
        # is already absent. Keep all other provider failures retryable and
        # avoid persisting provider response bodies or credentials.
        if job["action"] in ("domain_delete", "mailbox_delete", "alias_delete") and exc.code == 404:
            return b""
        raise RuntimeError("mail_provisioner_http_"+str(exc.code)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("mail_provisioner_unavailable") from exc

def finish_job(job,worker_id,error_code=None):
    with connect() as db:
        with db.cursor() as cur:
            if error_code is None:
                cur.execute("""UPDATE picho_mail_provisioning_jobs
                  SET status='succeeded',lease_owner=NULL,lease_expires_at=NULL,
                      last_error_code=NULL,completed_at=NOW(),updated_at=NOW()
                  WHERE id=%s AND status='processing' AND lease_owner=%s""",
                  (job["id"],worker_id))
                # A worker whose lease expired must not apply stale side effects.
                if cur.rowcount != 1:
                    return
                mailbox_status={"mailbox_create":"active","mailbox_suspend":"suspended",
                    "mailbox_reactivate":"active","mailbox_delete":"deleted"}.get(job["action"])
                if mailbox_status:
                    cur.execute("UPDATE picho_mailboxes SET status=%s,updated_at=NOW() WHERE id=%s AND tenant_id=%s",
                        (mailbox_status,job["resource_id"],job["tenant_id"]))
                if job["action"]=="domain_dkim_configure":
                    cur.execute("UPDATE picho_mail_domains SET dkim_status='configured',updated_at=NOW() WHERE id=%s AND tenant_id=%s",
                        (job["resource_id"],job["tenant_id"]))
                if job["action"]=="alias_delete":
                    cur.execute("DELETE FROM picho_mail_aliases WHERE id=%s AND tenant_id=%s",
                        (job["resource_id"],job["tenant_id"]))
            else:
                dead=int(job["attempts"])>=12
                delay=min(3600,30*(2**min(int(job["attempts"])-1,7)))
                cur.execute("""UPDATE picho_mail_provisioning_jobs
                  SET status=%s,lease_owner=NULL,lease_expires_at=NULL,
                      last_error_code=%s,available_at=NOW()+(%s * INTERVAL '1 second'),
                      updated_at=NOW()
                  WHERE id=%s AND status='processing' AND lease_owner=%s""",
                  ("dead" if dead else "pending",error_code[:80],delay,job["id"],worker_id))
                if cur.rowcount != 1:
                    return
                if dead and job["action"]=="domain_dkim_configure":
                    cur.execute("UPDATE picho_mail_domains SET dkim_status='failed',updated_at=NOW() WHERE id=%s AND tenant_id=%s",
                        (job["resource_id"],job["tenant_id"]))

def process_domain_setup(job):
    """Reconcile mail metadata, queue DKIM adapter work, and register Brevo."""
    from app.brevo_domains import register_brevo_sender_domain
    from app.mail_dns import _dkim_encryption_key, SELECTOR_PATTERN
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    import base64, secrets

    connection_id, tenant_id = str(job["resource_id"]), str(job["tenant_id"])
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("""SELECT id,hostname,status,connection_type FROM picho_domain_connections
                           WHERE id=%s AND tenant_id=%s""", (connection_id,tenant_id))
            connection=cur.fetchone()
            if not connection or connection["status"]!="active" or connection["connection_type"]!="ns":
                raise RuntimeError("active_ns_domain_context_required")
            cur.execute("""INSERT INTO picho_mail_domains(id,tenant_id,domain_name,status)
                           VALUES(%s,%s,%s,'verified')
                           ON CONFLICT(tenant_id,domain_name) DO NOTHING""",
                        (uuid4(),tenant_id,connection["hostname"]))
            cur.execute("""SELECT id,domain_name,dkim_selector,dkim_public_key FROM picho_mail_domains
                           WHERE tenant_id=%s AND domain_name=%s FOR UPDATE""",
                        (tenant_id,connection["hostname"]))
            mail_domain=cur.fetchone()
            if not mail_domain:
                raise RuntimeError("mail_domain_reconcile_failed")
            dkim_error = None
            try:
                if not mail_domain["dkim_public_key"]:
                    key=_dkim_encryption_key()
                    selector=os.getenv("PICHO_MAIL_DKIM_SELECTOR","picho")
                    if not SELECTOR_PATTERN.fullmatch(selector):
                        raise RuntimeError("mail_dkim_selector_invalid")
                    private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
                    private_pem=private.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
                    public_der=private.public_key().public_bytes(serialization.Encoding.DER,
                        serialization.PublicFormat.PKCS1)
                    public_key=base64.b64encode(public_der).decode("ascii")
                    nonce=secrets.token_bytes(12)
                    ciphertext=AESGCM(key).encrypt(nonce,private_pem,mail_domain["domain_name"].encode())
                    nonce_b64,cipher_b64=base64.b64encode(nonce).decode(),base64.b64encode(ciphertext).decode()
                    cur.execute("""UPDATE picho_mail_domains SET dkim_selector=%s,dkim_public_key=%s,
                        dkim_private_key_nonce=%s,dkim_private_key_ciphertext=%s,dkim_status='queued',updated_at=NOW()
                        WHERE id=%s AND tenant_id=%s""",
                        (selector,public_key,nonce_b64,cipher_b64,mail_domain["id"],tenant_id))
                    payload={"domain_name":mail_domain["domain_name"],"selector":selector,
                        "public_key":public_key,"private_key_nonce":nonce_b64,"private_key_ciphertext":cipher_b64}
                    encoded=json.dumps(payload,sort_keys=True,separators=(",",":"))
                    idem="picho-mail:domain_dkim_configure:"+str(mail_domain["id"])+":"+hashlib.sha256(encoded.encode()).hexdigest()[:24]
                    cur.execute("""INSERT INTO picho_mail_provisioning_jobs
                        (id,tenant_id,action,resource_id,idempotency_key,payload)
                        VALUES(%s,%s,'domain_dkim_configure',%s,%s,%s::jsonb)
                        ON CONFLICT(idempotency_key) DO NOTHING""",
                        (uuid4(),tenant_id,mail_domain["id"],idem,encoded))
    
            except Exception as exc:
                # Brevo registration is independent; still attempt it if DKIM
                # key custody/configuration is temporarily unavailable.
                dkim_error = exc
    # Brevo's GET-before-create registration is safe to retry; no mail DNS
    # baseline is published here (that remains behind operator readiness gates).
    register_brevo_sender_domain(mail_domain["id"],tenant_id,"domain-activation")
    if dkim_error:
        raise RuntimeError("mail_dkim_setup_pending") from dkim_error


def process_one(worker_id):
    job=claim_job(worker_id)
    if not job:
        return False
    try:
        if job["action"] == "domain_setup":
            process_domain_setup(job)
        elif job["action"] == "domain_delete":
            # Read the target first, but never hold a database row lock while
            # waiting for Cloudflare/Brevo. Provider calls are made only by the
            # ownership-aware cleanup helper and only for persisted resources.
            with connect() as db:
                with db.cursor() as cur:
                    cur.execute(
                        """SELECT m.id,m.domain_name,m.dkim_selector,
                                  (SELECT j.status FROM picho_mail_provisioning_jobs j
                                   WHERE j.tenant_id=m.tenant_id AND j.resource_id=m.id
                                     AND j.action='domain_dkim_configure'
                                   ORDER BY j.created_at DESC LIMIT 1) AS dkim_job_status,
                                  (SELECT j.last_error_code FROM picho_mail_provisioning_jobs j
                                   WHERE j.tenant_id=m.tenant_id AND j.resource_id=m.id
                                     AND j.action='domain_dkim_configure'
                                   ORDER BY j.created_at DESC LIMIT 1) AS dkim_job_error
                           FROM picho_mail_domains m
                           WHERE m.id=%s AND m.tenant_id=%s AND m.status='deleting'""",
                        (job["resource_id"], job["tenant_id"]),
                    )
                    domain_row=cur.fetchone()
                    domain_exists=domain_row is not None
                    cur.execute(
                        """SELECT COUNT(*) AS remaining FROM picho_mailboxes
                           WHERE domain_id=%s AND tenant_id=%s AND status<>'deleted'""",
                        (job["resource_id"], job["tenant_id"]),
                    )
                    remaining=int(cur.fetchone()["remaining"])
            if domain_exists:
                if remaining:
                    raise RuntimeError("mail_domain_mailboxes_not_deleted")
                from app.brevo_domains import delete_brevo_sender_domain_and_owned_dns
                delete_brevo_sender_domain_and_owned_dns(
                    str(job["resource_id"]),str(job["tenant_id"])
                )
                # DKIM keys and selector/path maps are local adapter resources.
                # Clean them only when this domain actually has a saved selector.
                if domain_row.get("dkim_selector"):
                    adapter_configured = (
                        bool(os.getenv("PICHO_MAIL_PROVISIONER_URL", "").strip())
                        and len(os.getenv("PICHO_MAIL_PROVISIONER_TOKEN", "")) >= 32
                    )
                    if adapter_configured:
                        adapter_request({
                            "action": "domain_delete",
                            "resource_id": str(job["resource_id"]),
                            "tenant_id": str(job["tenant_id"]),
                            "payload": {
                                "domain_name": domain_row["domain_name"],
                                "selector": domain_row["dkim_selector"],
                            },
                            "idempotency_key": "picho-mail:domain_delete:" + str(job["resource_id"]),
                        })
                    elif domain_row.get("dkim_job_status") is None or domain_row.get("dkim_job_error") in (
                        "mail_provisioner_not_configured", "mail_dkim_encryption_key_not_configured"
                    ):
                        # No adapter call could have installed this key; do not
                        # leave a mail domain stuck waiting for an absent adapter.
                        pass
                    else:
                        raise RuntimeError("mail_delete_adapter_not_configured")
                # A dead DKIM configure job is superseded by the confirmed
                # domain cleanup; it must not remain as a blocker or alert.
                with connect() as cleanup_db:
                    with cleanup_db.cursor() as cleanup_cur:
                        cleanup_cur.execute(
                            """UPDATE picho_mail_provisioning_jobs
                               SET status='succeeded',lease_owner=NULL,lease_expires_at=NULL,
                                   last_error_code=NULL,completed_at=NOW(),updated_at=NOW()
                               WHERE tenant_id=%s AND resource_id=%s
                                 AND action='domain_dkim_configure' AND status='dead'""",
                            (job["tenant_id"],job["resource_id"]),
                        )
                # Commit the local delete only after every owned external
                # resource has been confirmed absent. A missing local row is
                # already complete and is handled idempotently on retry.
                with connect() as cleanup_db:
                    with cleanup_db.cursor() as cleanup_cur:
                        cleanup_cur.execute(
                            """DELETE FROM picho_mail_domains m
                               WHERE m.id=%s AND m.tenant_id=%s AND m.status='deleting'
                                 AND NOT EXISTS (
                                   SELECT 1 FROM picho_mailboxes b
                                   WHERE b.domain_id=m.id AND b.tenant_id=m.tenant_id
                                     AND b.status<>'deleted'
                                 )
                                 AND NOT EXISTS (
                                   SELECT 1 FROM picho_mail_aliases a
                                   WHERE a.domain_id=m.id AND a.tenant_id=m.tenant_id
                                 )""",
                            (job["resource_id"],job["tenant_id"]),
                        )
                        if cleanup_cur.rowcount != 1:
                            raise RuntimeError("mail_domain_delete_not_ready")
            finish_job(job,worker_id)
        else:
            create_action = {"mailbox_delete": "mailbox_create", "alias_delete": "alias_create"}.get(job["action"])
            if create_action and delete_resource_was_never_provisioned(job, create_action):
                # The matching CREATE failed before any adapter request could
                # be made, so there is no external resource to delete.
                pass
            else:
                adapter_request(job)
        if job["action"] != "domain_delete":
            finish_job(job,worker_id)
    except Exception as exc:
        code=str(exc).split()[0][:80] or "mail_provisioner_error"
        finish_job(job,worker_id,code)
    return True

def run():
    worker_id=os.getenv("PICHO_MAIL_WORKER_ID") or (socket.gethostname()+"-"+uuid4().hex[:8])
    idle=float(os.getenv("PICHO_MAIL_WORKER_IDLE_SECONDS","3"))
    while True:
        # Domain setup jobs also orchestrate Brevo and must run even while the
        # private mail adapter is not configured. Adapter-specific jobs will
        # remain retryable in the same durable queue until its credentials exist.
        if not process_one(worker_id):
            time.sleep(max(1,min(idle,30)))

if __name__=="__main__":
    run()
