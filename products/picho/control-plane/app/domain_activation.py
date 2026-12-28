"""Read-only nameserver delegation and Cloudflare activation checks (PH-DOMAIN-04)."""
from __future__ import annotations

import os
import hashlib
from urllib.parse import urlsplit
import json
from typing import Any
from uuid import UUID, uuid4

import dns.flags
import dns.message
import dns.name
import dns.query
import dns.rdatatype
import dns.resolver
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.rows import dict_row

from app.auth import current_identity
from app import cloudflare_dns

router = APIRouter(tags=["admin domains"])


def operator(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    return identity


def customer(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "customer" or not identity.get("tenant_id"):
        raise HTTPException(403, "customer_account_required")
    return identity


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def public_nameservers(hostname: str) -> list[str]:
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 5
    answers = resolver.resolve(hostname, "NS", lifetime=5)
    return sorted({str(item.target).rstrip(".").lower() for item in answers})


def authoritative_soa_seen(hostname: str, nameservers: list[str]) -> bool:
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 4
    zone_name = dns.name.from_text(hostname.rstrip(".") + ".")
    if not nameservers:
        return False
    for nameserver in nameservers:
        authoritative = False
        try:
            addresses = resolver.resolve(nameserver, "A", lifetime=4)
            for address in addresses:
                query = dns.message.make_query(hostname, dns.rdatatype.SOA)
                response = dns.query.udp(query, str(address), timeout=4)
                if response.flags & dns.flags.AA and any(
                    rrset.rdtype == dns.rdatatype.SOA and rrset.name == zone_name
                    for rrset in response.answer
                ):
                    authoritative = True
                    break
        except Exception:
            pass
        if not authoritative:
            return False
    return True


def evaluate_activation(
    provider_status: str, assigned_nameservers: list[str],
    observed_nameservers: list[str], authoritative: bool,
) -> tuple[str, str | None]:
    assigned = {item.rstrip(".").lower() for item in assigned_nameservers}
    observed = {item.rstrip(".").lower() for item in observed_nameservers}
    if provider_status in {"deleted", "moved"}:
        return "failed", "cloudflare_zone_" + provider_status
    if provider_status != "active":
        return "awaiting_nameserver_delegation", "cloudflare_zone_not_active"
    if not assigned or observed != assigned:
        return "awaiting_nameserver_delegation", "nameserver_delegation_pending"
    if not authoritative:
        return "awaiting_nameserver_delegation", "authoritative_dns_response_pending"
    return "active", None


def check_domain_activation(connection_id: UUID, tenant_id: str | None = None) -> dict[str, Any] | None:
    with connect() as db:
        with db.cursor() as cur:
            if tenant_id is None:
                cur.execute(
                    """SELECT id,tenant_id,site_id,hostname,connection_type,status,provider_name,
                              provider_zone_id,nameservers
                       FROM picho_domain_connections WHERE id=%s""",
                    (str(connection_id),),
                )
            else:
                cur.execute(
                    """SELECT id,site_id,hostname,connection_type,status,provider_name,
                              provider_zone_id,nameservers
                       FROM picho_domain_connections WHERE id=%s AND tenant_id=%s""",
                    (str(connection_id), tenant_id),
                )
            domain = cur.fetchone()
    if domain is None:
        return None
    if domain["connection_type"] != "ns":
        raise ValueError("activation_check_requires_ns_connection")
    if domain["provider_name"] != "cloudflare" or not domain["provider_zone_id"]:
        raise ValueError("cloudflare_zone_not_provisioned")

    assigned = [str(item).rstrip(".").lower() for item in (domain["nameservers"] or [])]

    # Bind an unassigned domain connection to the tenant's only eligible
    # published website before the external DNS check. This records intent
    # only; picho_domains is still created exclusively after NS activation.
    # If zero or multiple sites qualify, leave the association untouched.
    if not domain.get("site_id"):
        with connect() as db:
            with db.cursor() as cur:
                cur.execute(
                    """SELECT id FROM picho_sites
                       WHERE tenant_id=%s AND status='active'
                         AND published_release_id IS NOT NULL
                       ORDER BY created_at""",
                    (str(domain.get("tenant_id") or tenant_id or ""),),
                )
                candidates = cur.fetchall()
                if len(candidates) == 1:
                    candidate_id = candidates[0]["id"]
                    cur.execute(
                        """UPDATE picho_domain_connections SET site_id=%s,updated_at=NOW()
                           WHERE id=%s AND site_id IS NULL
                           RETURNING site_id""",
                        (str(candidate_id), str(connection_id)),
                    )
                    attached = cur.fetchone()
                    if attached:
                        domain["site_id"] = attached["site_id"]
    try:
        zone_response = cloudflare_dns._zone_request("GET", domain["provider_zone_id"])
        zone = zone_response.get("result") or {}
        observed = public_nameservers(domain["hostname"])
        authoritative = authoritative_soa_seen(domain["hostname"], assigned)
        status, error = evaluate_activation(
            str(zone.get("status") or ""), assigned, observed, authoritative
        )
    except cloudflare_dns.CloudflareError as exc:
        status, error = "failed", str(exc)[:240]
        observed = []
        authoritative = False
    except Exception:
        status, error = "awaiting_nameserver_delegation", "dns_delegation_check_unavailable"
        observed = []
        authoritative = False

    with connect() as db:
        with db.cursor() as cur:
            if tenant_id is None:
                cur.execute(
                    """UPDATE picho_domain_connections
                       SET status=%s,activation_checked_at=NOW(),
                           activation_attempts=activation_attempts+1,
                           activation_error=%s,updated_at=NOW()
                       WHERE id=%s AND provider_zone_id=%s
                       RETURNING id,tenant_id,hostname,connection_type""",
                    (status, error, str(connection_id), domain["provider_zone_id"]),
                )
            else:
                cur.execute(
                    """UPDATE picho_domain_connections
                       SET status=%s,activation_checked_at=NOW(),
                           activation_attempts=activation_attempts+1,
                           activation_error=%s,updated_at=NOW()
                       WHERE id=%s AND provider_zone_id=%s AND tenant_id=%s
                       RETURNING id,tenant_id,hostname,connection_type""",
                    (status, error, str(connection_id), domain["provider_zone_id"], tenant_id),
                )
            activated = cur.fetchone()
            # Activation and its downstream trigger commit atomically. Repeated
            # verification safely reasserts the same idempotent job.
            hosting_status = "not_applicable"
            if activated and status == "active" and activated["connection_type"] == "ns":
                # NS activation proves control of this hostname. Bridge it into
                # the static-hosting registry when the customer selected a site.
                # This is a database-only association: it does not write DNS.
                site_id = domain.get("site_id")
                # If the customer omitted the optional website selector, safely
                # attach the domain only when exactly one published active site
                # exists for the tenant. Never guess when multiple sites qualify.
                if not site_id:
                    cur.execute(
                        """SELECT id FROM picho_sites
                           WHERE tenant_id=%s AND status='active'
                             AND published_release_id IS NOT NULL
                           ORDER BY created_at""",
                        (str(activated["tenant_id"]),),
                    )
                    candidates = cur.fetchall()
                    if len(candidates) == 1:
                        site_id = candidates[0]["id"]
                        cur.execute(
                            """UPDATE picho_domain_connections SET site_id=%s,updated_at=NOW()
                               WHERE id=%s AND tenant_id=%s AND site_id IS NULL""",
                            (str(site_id), str(activated["id"]), str(activated["tenant_id"])),
                        )
                if site_id:
                    cur.execute(
                        """INSERT INTO picho_domains
                           (id,tenant_id,site_id,hostname,verification_token,status,verified_at)
                           SELECT %s,%s,%s,%s,%s,'verified',NOW()
                           FROM picho_sites s
                           WHERE s.id=%s AND s.tenant_id=%s AND s.status='active'
                             AND s.published_release_id IS NOT NULL
                           ON CONFLICT(hostname) DO NOTHING""",
                        (uuid4(), str(activated["tenant_id"]), str(site_id),
                         activated["hostname"], "picho-ns-verified:" + str(activated["id"]),
                         str(site_id), str(activated["tenant_id"])),
                    )
                    # Do not silently reassign an existing hostname mapping.
                    cur.execute(
                        """SELECT tenant_id,site_id,status FROM picho_domains
                           WHERE hostname=%s""",
                        (activated["hostname"],),
                    )
                    mapping = cur.fetchone()
                    cur.execute(
                        """SELECT status,published_release_id FROM picho_sites
                           WHERE id=%s AND tenant_id=%s""",
                        (str(site_id), str(activated["tenant_id"])),
                    )
                    hosting_site = cur.fetchone()
                    if mapping is None or str(mapping["tenant_id"]) != str(activated["tenant_id"]) or str(mapping["site_id"]) != str(site_id):
                        hosting_status = "domain_mapping_conflict"
                    elif mapping["status"] != "verified":
                        hosting_status = "domain_mapping_not_verified"
                    elif hosting_site is None:
                        hosting_status = "site_unavailable"
                    elif hosting_site["status"] == "suspended":
                        hosting_status = "site_suspended"
                    elif hosting_site["status"] != "active" or not hosting_site["published_release_id"]:
                        hosting_status = "awaiting_publication"
                    else:
                        hosting_status = "ready"
                else:
                    hosting_status = "awaiting_site_assignment"

                payload = {"domain_connection_id": str(activated["id"]),
                           "domain_name": activated["hostname"]}
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
                cur.execute(
                    """INSERT INTO picho_mail_provisioning_jobs
                       (id,tenant_id,action,resource_id,idempotency_key,payload)
                       VALUES(%s,%s,'domain_setup',%s,%s,%s::jsonb)
                       ON CONFLICT(idempotency_key) DO NOTHING""",
                    (uuid4(), str(activated["tenant_id"]), str(activated["id"]),
                     "picho-domain-setup:" + str(activated["id"]), encoded),
                )
    # DNS creation is deliberately opt-in at deployment level. When enabled,
    # only an absent apex web-routing record is added; customer records are never
    # replaced, edited, or deleted. Conflicts remain visible for operator review.
    routing_status = "not_attempted"
    if (status == "active" and hosting_status == "ready"
            and os.getenv("PICHO_AUTO_WEBSITE_DNS_ENABLED", "").strip().lower() == "true"):
        base_url = os.getenv("PICHO_PUBLIC_BASE_URL", "").strip()
        try:
            parsed = urlsplit(base_url)
            target = (parsed.hostname or "").rstrip(".").lower()
            if parsed.scheme != "https" or not target or parsed.username or parsed.password or parsed.query or parsed.fragment or target == domain["hostname"]:
                routing_status = "target_unavailable"
            else:
                records = cloudflare_dns.list_zone_records(str(domain["provider_zone_id"]), domain["hostname"])
                web_records = [r for r in records if str(r.get("type", "")).upper() in {"A", "AAAA", "CNAME"}]
                exact = [r for r in web_records if str(r.get("type", "")).upper() == "CNAME"
                         and str(r.get("content", "")).rstrip(".").lower() == target]
                if exact:
                    routing_status = "already_configured"
                elif web_records:
                    routing_status = "conflict_requires_review"
                else:
                    cloudflare_dns.create_zone_record(str(domain["provider_zone_id"]), {
                        "type": "CNAME", "name": domain["hostname"], "content": target,
                        "ttl": 1, "proxied": True,
                    })
                    routing_status = "created"
        except cloudflare_dns.CloudflareError:
            routing_status = "provider_error"
    return {
        "id": str(connection_id),
        "hostname": domain["hostname"],
        "website_routing_status": routing_status,
        "status": status,
        "provider_status": (zone.get("status") if "zone" in locals() else None),
        "assigned_nameservers": assigned,
        "observed_nameservers": observed,
        "authoritative_soa": authoritative,
        "activation_error": error,
        "hosting_status": hosting_status if "hosting_status" in locals() else "not_active",
    }


@router.post("/api/v1/customer/domain-connections/{connection_id}/verify-nameservers")
def customer_verify_domain_nameservers(
    connection_id: UUID, identity: dict = Depends(customer),
) -> dict[str, object]:
    try:
        result = check_domain_activation(connection_id, identity["tenant_id"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "domain_connection_not_found")
    return result


@router.post("/api/v1/admin/domain-connections/{connection_id}/check-activation")
def operator_check_domain_activation(
    connection_id: UUID, identity: dict = Depends(operator),
) -> dict[str, object]:
    try:
        result = check_domain_activation(connection_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "domain_connection_not_found")
    return result
