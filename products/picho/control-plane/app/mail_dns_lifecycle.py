"""Staged, additive mail DNS publication for NS-managed customer domains.

Brevo TXT and DMARC publication remains owned by brevo_domains. This module
publishes Picho DKIM, customer-approved SPF, and MX only after operator
inbound-readiness approval. It never updates or deletes a customer record.
"""
from __future__ import annotations

import os
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app import cloudflare_dns


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=5,
        row_factory=dict_row,
    )


def publish_ready_mail_dns(domain_id: str, tenant_id: str) -> dict[str, Any]:
    if os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").strip().lower() != "true":
        return {"status": "waiting", "reason": "mail_service_not_enabled"}
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT m.id,m.domain_name,m.status,m.dkim_status,m.dkim_selector,
                          m.dkim_public_key,m.spf_record,m.dns_initial_propagated,
                          d.connection_type,d.status AS connection_status,
                          d.provider_name,d.provider_zone_id,
                          b.dns_publication_status
                   FROM picho_mail_domains m
                   JOIN picho_domain_connections d
                     ON d.tenant_id=m.tenant_id AND d.hostname=m.domain_name
                   LEFT JOIN picho_brevo_sender_domains b
                     ON b.tenant_id=m.tenant_id AND b.mail_domain_id=m.id
                   WHERE m.id=%s AND m.tenant_id=%s
                   FOR UPDATE OF m""",
                (domain_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return {"status": "skipped", "reason": "mail_domain_not_found"}
            if row["dns_initial_propagated"]:
                return {"status": "already_complete", "changed": False}
            if row["status"] not in ("verified", "active"):
                return {"status": "waiting", "reason": "mail_domain_not_verified"}
            if row["connection_type"] != "ns" or row["connection_status"] != "active":
                return {"status": "waiting", "reason": "active_ns_connection_required"}
            if row["provider_name"] != "cloudflare" or not row["provider_zone_id"]:
                return {"status": "waiting", "reason": "cloudflare_zone_not_assigned"}
            if row["dns_publication_status"] in (None, "conflict"):
                return {"status": "waiting", "reason": "brevo_dns_not_ready"}
            if row["dkim_status"] != "configured" or not row["dkim_selector"] or not row["dkim_public_key"]:
                return {"status": "waiting", "reason": "mail_dkim_not_configured"}

            zone_id = str(row["provider_zone_id"])
            name = str(row["domain_name"]).rstrip(".").lower()
            zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
            if (
                str(zone.get("id") or "") != zone_id
                or str(zone.get("name") or "").rstrip(".").lower() != name
                or zone.get("status") != "active"
            ):
                raise cloudflare_dns.CloudflareError("customer_cloudflare_zone_identity_mismatch")

            published: list[dict[str, Any]] = []
            dkim = cloudflare_dns.create_zone_record(zone_id, {
                "type": "TXT",
                "name": f"{row['dkim_selector']}._domainkey.{name}",
                "content": "v=DKIM1; k=rsa; p=" + row["dkim_public_key"],
                "ttl": 1,
                "proxied": False,
            })
            published.append({"stage": "dkim", "created": dkim["created"]})

            spf_ready = bool(row["spf_record"])
            if spf_ready:
                spf = cloudflare_dns.create_zone_record(zone_id, {
                    "type": "TXT", "name": name, "content": row["spf_record"],
                    "ttl": 1, "proxied": False,
                })
                published.append({"stage": "spf", "created": spf["created"]})

            inbound_ready = os.getenv("PICHO_MAIL_INBOUND_READY", "false").strip().lower() == "true"
            if inbound_ready:
                mail_host = os.getenv("PICHO_MAIL_HOSTNAME", "").strip().rstrip(".").lower()
                if not mail_host:
                    return {"status": "waiting", "reason": "mail_hostname_not_configured", "published": published}
                mx = cloudflare_dns.create_zone_record(zone_id, {
                    "type": "MX", "name": name, "content": mail_host + ".",
                    "priority": 10, "ttl": 1, "proxied": False,
                })
                published.append({"stage": "mx", "created": mx["created"]})

            complete = spf_ready and inbound_ready
            if complete:
                cur.execute(
                    """UPDATE picho_mail_domains
                       SET dns_initial_propagated=TRUE,dns_initial_propagated_at=NOW(),
                           updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s AND dns_initial_propagated=FALSE""",
                    (domain_id, tenant_id),
                )
            return {
                "status": "propagated" if complete else "partial",
                "changed": any(item["created"] for item in published),
                "published": published,
                "waiting_for": [
                    reason for condition, reason in (
                        (not spf_ready, "customer_spf_policy_not_configured"),
                        (not inbound_ready, "mail_inbound_readiness_not_approved"),
                    ) if condition
                ],
            }


def reconcile_ready_mail_dns(limit: int = 50) -> int:
    """Retry unfinished staged publication; exact records are reused, conflicts surfaced."""
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,tenant_id FROM picho_mail_domains
                   WHERE status IN ('verified','active')
                     AND dkim_status='configured'
                     AND dns_initial_propagated=FALSE
                   ORDER BY updated_at LIMIT %s""",
                (max(1, min(int(limit), 200)),),
            )
            rows = cur.fetchall()
    attempted = 0
    for row in rows:
        attempted += 1
        try:
            publish_ready_mail_dns(str(row["id"]), str(row["tenant_id"]))
        except cloudflare_dns.CloudflareError as exc:
            # Persist conflicts for the operator inventory; never repair them
            # automatically. Transient provider failures remain retryable.
            if "conflict" in str(exc).lower():
                with connect() as db:
                    with db.cursor() as cur:
                        cur.execute(
                            """UPDATE picho_brevo_sender_domains
                               SET dns_publication_status='conflict',updated_at=NOW()
                               WHERE tenant_id=%s AND mail_domain_id=%s""",
                            (row["tenant_id"], row["id"]),
                        )
            continue
    return attempted
