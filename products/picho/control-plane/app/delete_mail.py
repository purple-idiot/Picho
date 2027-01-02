"""Synchronous mail-domain deletion after provider cleanup.

The existing Brevo-domain service owns the provider lifecycle: it deletes the
persisted Brevo domain and only the exact Cloudflare DNS records Picho owns.
Once that function returns successfully (including provider 404/already-absent
cases), this module immediately removes the local mail-domain records.
No adapter or provisioning worker is involved.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException


def delete_mail_domain(domain_id: UUID, who: dict, confirm_brevo_delete: bool, connect, audit):
    from app.brevo_domains import (
        BrevoError,
        delete_brevo_sender_domain_and_owned_dns,
    )
    from app import cloudflare_dns

    tenant_id = str(who["tenant_id"])

    # Verify tenant ownership before making any provider request.
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id, domain_name
                   FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s""",
                (str(domain_id), tenant_id),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")

    # This is the single source of truth for Brevo + owned Cloudflare cleanup.
    # It returns only after both providers confirm deletion/already-absent.
    try:
        delete_brevo_sender_domain_and_owned_dns(str(domain_id), tenant_id)
    except BrevoError as exc:
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, exc.code) from exc
    except cloudflare_dns.CloudflareError as exc:
        status_code = getattr(exc, "status_code", None)
        status = 503 if status_code is None or status_code >= 500 or status_code == 429 else 502
        raise HTTPException(status, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc

    # Provider cleanup is complete. Delete local state immediately; do not
    # enqueue or wait for any adapter, provisioning job, or background worker.
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (str(domain_id), tenant_id),
            )
            if not cur.fetchone():
                return {"status": "deleted", "domain_name": domain["domain_name"]}

            cur.execute(
                """DELETE FROM picho_mail_abuse_reports
                   WHERE tenant_id=%s AND (
                     domain_id=%s OR mailbox_id IN (
                       SELECT id FROM picho_mailboxes
                       WHERE tenant_id=%s AND domain_id=%s
                     )
                   )""",
                (tenant_id, str(domain_id), tenant_id, str(domain_id)),
            )
            cur.execute(
                """DELETE FROM picho_brevo_sender_domain_events
                   WHERE tenant_id=%s AND sender_domain_id IN (
                     SELECT id FROM picho_brevo_sender_domains
                     WHERE tenant_id=%s AND mail_domain_id=%s
                   )""",
                (tenant_id, tenant_id, str(domain_id)),
            )
            cur.execute(
                """DELETE FROM picho_mail_provisioning_jobs
                   WHERE tenant_id=%s AND resource_id IN (
                     SELECT id FROM picho_mailboxes WHERE tenant_id=%s AND domain_id=%s
                     UNION
                     SELECT id FROM picho_mail_aliases WHERE tenant_id=%s AND domain_id=%s
                   )""",
                (tenant_id, tenant_id, str(domain_id), tenant_id, str(domain_id)),
            )
            cur.execute(
                "DELETE FROM picho_mail_aliases WHERE tenant_id=%s AND domain_id=%s",
                (tenant_id, str(domain_id)),
            )
            cur.execute(
                "DELETE FROM picho_mailboxes WHERE tenant_id=%s AND domain_id=%s",
                (tenant_id, str(domain_id)),
            )
            cur.execute(
                """DELETE FROM picho_mail_provisioning_jobs
                   WHERE tenant_id=%s AND resource_id=%s""",
                (tenant_id, str(domain_id)),
            )
            cur.execute(
                """DELETE FROM picho_brevo_sender_domains
                   WHERE tenant_id=%s AND mail_domain_id=%s""",
                (tenant_id, str(domain_id)),
            )
            cur.execute(
                "DELETE FROM picho_mail_domains WHERE tenant_id=%s AND id=%s",
                (tenant_id, str(domain_id)),
            )
            if cur.rowcount != 1:
                raise RuntimeError("mail_domain_delete_not_completed")
            audit(
                cur, who, "mail_domain_deleted", domain_id,
                {"domain_name": domain["domain_name"], "provider": "brevo_cloudflare"},
            )

    return {"status": "deleted", "domain_name": domain["domain_name"]}
