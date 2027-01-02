"""Simple, Brevo-first mail-domain deletion.

The first request checks the persisted Brevo association. A missing provider
resource is already clean and permits local cleanup. An existing provider
resource requires an explicit second request from the customer before DELETE.
No Cloudflare or mail-adapter calls are made by this module.
"""
from __future__ import annotations

from uuid import UUID
from fastapi import HTTPException


def delete_mail_domain(domain_id: UUID, who: dict, confirm_brevo_delete: bool, connect, audit):
    from app.brevo_domains import BrevoError, _brevo_request, _domain_config
    import urllib.parse

    tenant_id = who["tenant_id"]
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id, domain_name, status
                   FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s
                   FOR UPDATE""",
                (domain_id, tenant_id),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            cur.execute(
                """SELECT provider_domain_name
                   FROM picho_brevo_sender_domains
                   WHERE mail_domain_id=%s AND tenant_id=%s""",
                (domain_id, tenant_id),
            )
            brevo_link = cur.fetchone()

    provider_domain = (
        str(brevo_link["provider_domain_name"]).strip().rstrip(".").lower()
        if brevo_link and brevo_link.get("provider_domain_name") else None
    )

    # First pass: a Brevo 404 means there is nothing to confirm or delete.
    # Existing resource: ask the UI to obtain explicit customer confirmation.
    if provider_domain and not confirm_brevo_delete:
        try:
            _domain_config(provider_domain)
        except BrevoError as exc:
            if exc.status_code != 404:
                raise HTTPException(
                    503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502,
                    exc.code,
                ) from exc
        else:
            return {
                "status": "confirmation_required",
                "confirmation_required": True,
                "domain_name": domain["domain_name"],
                "provider": "brevo",
            }

    # Confirmed second pass: delete Brevo only. A provider 404 is success.
    if provider_domain and confirm_brevo_delete:
        try:
            _brevo_request(
                "DELETE",
                "/senders/domains/" + urllib.parse.quote(provider_domain, safe=""),
            )
        except BrevoError as exc:
            if exc.status_code != 404:
                raise HTTPException(
                    503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502,
                    exc.code,
                ) from exc

    # All local mail-domain records are removed together. No unrelated abuse
    # reports, hosting-domain records, DNS records, or customer files are touched.
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (domain_id, tenant_id),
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
                (tenant_id, domain_id, tenant_id, domain_id),
            )
            cur.execute(
                """DELETE FROM picho_brevo_sender_domain_events
                   WHERE tenant_id=%s AND sender_domain_id IN (
                     SELECT id FROM picho_brevo_sender_domains
                     WHERE tenant_id=%s AND mail_domain_id=%s
                   )""",
                (tenant_id, tenant_id, domain_id),
            )
            cur.execute(
                """DELETE FROM picho_mail_provisioning_jobs
                   WHERE tenant_id=%s AND resource_id IN (
                     SELECT id FROM picho_mailboxes WHERE tenant_id=%s AND domain_id=%s
                     UNION
                     SELECT id FROM picho_mail_aliases WHERE tenant_id=%s AND domain_id=%s
                   )""",
                (tenant_id, tenant_id, domain_id, tenant_id, domain_id),
            )
            cur.execute(
                "DELETE FROM picho_mail_aliases WHERE tenant_id=%s AND domain_id=%s",
                (tenant_id, domain_id),
            )
            cur.execute(
                "DELETE FROM picho_mailboxes WHERE tenant_id=%s AND domain_id=%s",
                (tenant_id, domain_id),
            )
            cur.execute(
                """DELETE FROM picho_mail_provisioning_jobs
                   WHERE tenant_id=%s AND resource_id=%s""",
                (tenant_id, domain_id),
            )
            cur.execute(
                """DELETE FROM picho_brevo_sender_domains
                   WHERE tenant_id=%s AND mail_domain_id=%s""",
                (tenant_id, domain_id),
            )
            cur.execute(
                "DELETE FROM picho_mail_domains WHERE tenant_id=%s AND id=%s",
                (tenant_id, domain_id),
            )
            if cur.rowcount != 1:
                raise RuntimeError("mail_domain_delete_not_completed")
            audit(
                cur, who, "mail_domain_deleted", domain_id,
                {"domain_name": domain["domain_name"], "provider": "brevo"},
            )

    return {"status": "deleted", "domain_name": domain["domain_name"]}
