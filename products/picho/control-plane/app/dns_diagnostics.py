"""Read-only DNS diagnostics and timestamped health snapshots (PH-DOMAIN-08)."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4
from urllib.parse import urlsplit

import dns.exception
import dns.resolver
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.rows import dict_row

from app.auth import current_identity
from app import cloudflare_dns
from app.domain_activation import authoritative_soa_seen
from app.mail_dns import _dmarc_is_valid, _mail_hostname, _spf_is_valid, dkim_txt_matches

router = APIRouter(tags=["domain DNS diagnostics"])


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def _customer(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "customer" or not identity.get("tenant_id"):
        raise HTTPException(403, "customer_account_required")
    return identity


def _operator(identity: dict = Depends(current_identity)) -> dict:
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    return identity


def _lookup_dns(name: str, record_type: str) -> list[str] | None:
    """Return public DNS values; [] means absent and None means lookup unavailable."""
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = 2.0
        resolver.lifetime = 5.0
        answers = resolver.resolve(name, record_type)
        if record_type == "MX":
            return sorted({
                f"{int(item.preference)} {str(item.exchange).rstrip('.').lower()}"
                for item in answers
            })
        if record_type in {"CNAME", "NS"}:
            return sorted({str(item.target).rstrip(".").lower() for item in answers})
        if record_type == "TXT":
            return sorted({
                b"".join(item.strings).decode("utf-8", "replace")
                for item in answers
            })
        return sorted({str(item).lower() for item in answers})
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except (dns.exception.DNSException, OSError, ValueError):
        return None



def _lookup_soa_zone(name: str) -> str | None:
    """Return the enclosing authoritative zone for an owner, including subdomains."""
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = 2.0
        resolver.lifetime = 5.0
        answer = resolver.resolve(name, "SOA")
        return str(answer.rrset.name).rstrip(".").lower()
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return ""
    except (dns.exception.DNSException, OSError, ValueError):
        return None

def compare_dns_values(
    expected: list[str] | None, observed: list[str] | None, record_type: str = ""
) -> str:
    """Classify exact RRsets; TXT content remains case-sensitive."""
    if observed is None:
        return "unavailable"
    if expected is None:
        return "not_configured"
    if not observed:
        return "missing"
    if record_type.upper() == "TXT":
        normalize = lambda values: {str(value).strip() for value in values}
    else:
        normalize = lambda values: {str(value).strip().rstrip(".").lower() for value in values}
    return "present" if normalize(expected) == normalize(observed) else "conflict"


def evaluate_website_route(
    expected_target: str,
    observed_cname: list[str] | None,
    observed_a: list[str] | None,
    observed_aaaa: list[str] | None,
    target_a: list[str] | None,
    target_aaaa: list[str] | None,
) -> str:
    """Validate CNAME or apex-flattened A/AAAA routing to the configured ingress."""
    if observed_cname is None or observed_a is None or observed_aaaa is None:
        return "unavailable"
    expected = expected_target.rstrip(".").lower()
    if observed_cname:
        # A and AAAA queries follow a CNAME and therefore also return the
        # target's addresses. The CNAME RRset itself is the authoritative test.
        return "present" if observed_cname == [expected] else "conflict"
    actual_ips = set(observed_a) | set(observed_aaaa)
    target_ips = set(target_a or []) | set(target_aaaa or [])
    if not actual_ips:
        return "missing"
    if target_a is None or target_aaaa is None or not target_ips:
        return "unavailable"
    return "present" if actual_ips.intersection(target_ips) else "conflict"


def evaluate_delegation(
    connection_type: str,
    assigned_nameservers: list[str],
    observed_nameservers: list[str] | None,
    authoritative_soa: bool | None,
) -> str:
    if observed_nameservers is None or authoritative_soa is None:
        return "unavailable"
    if not observed_nameservers:
        return "missing"
    assigned = {item.rstrip(".").lower() for item in assigned_nameservers}
    observed = {item.rstrip(".").lower() for item in observed_nameservers}
    if connection_type == "ns" and assigned != observed:
        return "conflict"
    return "present" if authoritative_soa else "missing"


def overall_dns_status(checks: list[dict[str, Any]]) -> str:
    states = {str(item.get("status")) for item in checks}
    if "conflict" in states:
        return "conflict"
    if "unavailable" in states:
        return "unavailable"
    if "missing" in states:
        return "degraded"
    if "not_configured" in states:
        return "incomplete"
    return "healthy"


def _check(
    category: str,
    record_type: str,
    name: str,
    expected: list[str] | None,
    observed: list[str] | None,
    detail: str,
) -> dict[str, Any]:
    return {
        "category": category,
        "record_type": record_type,
        "record_name": name,
        "expected": expected,
        "observed": observed,
        "status": compare_dns_values(expected, observed, record_type),
        "detail": detail,
    }


def _website_check(hostname: str) -> dict[str, Any]:
    base_url = os.getenv("PICHO_PUBLIC_BASE_URL", "").strip()
    try:
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("invalid_public_ingress")
        target = parsed.hostname.rstrip(".").lower()
    except ValueError:
        return {
            "category": "website",
            "record_type": "A/AAAA/CNAME",
            "record_name": hostname,
            "expected": None,
            "observed": None,
            "status": "not_configured",
            "detail": "A valid HTTPS PICHO_PUBLIC_BASE_URL is required before website routing can be checked.",
        }
    if target == hostname:
        return {
            "category": "website",
            "record_type": "A/AAAA/CNAME",
            "record_name": hostname,
            "expected": None,
            "observed": None,
            "status": "not_configured",
            "detail": "The public ingress hostname cannot be the customer hostname.",
        }
    cname = _lookup_dns(hostname, "CNAME")
    actual_a = _lookup_dns(hostname, "A")
    actual_aaaa = _lookup_dns(hostname, "AAAA")
    target_a = _lookup_dns(target, "A")
    target_aaaa = _lookup_dns(target, "AAAA")
    status = evaluate_website_route(
        target, cname, actual_a, actual_aaaa, target_a, target_aaaa
    )
    return {
        "category": "website",
        "record_type": "A/AAAA/CNAME",
        "record_name": hostname,
        "expected": {"cname_target": target, "flattened_ip_target": "A/AAAA of " + target},
        "observed": {"cname": cname, "a": actual_a, "aaaa": actual_aaaa},
        "status": status,
        "detail": {
            "present": "Website DNS resolves to the configured Picho public ingress.",
            "missing": "No website routing record is publicly visible yet.",
            "conflict": "The public website routing target differs from the configured Picho ingress.",
            "unavailable": "The DNS resolver or configured ingress target could not be checked.",
        }.get(status, "Website routing check completed."),
    }


def _delegation_check(domain: dict[str, Any]) -> dict[str, Any]:
    hostname = domain["hostname"]
    if domain["connection_type"] == "ns":
        zone_name = hostname
        observed = _lookup_dns(zone_name, "NS")
    else:
        # External TXT connections may be subdomains. Query SOA first to find
        # their enclosing zone, then inspect that zone's authoritative NS set.
        zone_name = _lookup_soa_zone(hostname)
        observed = None if zone_name is None else (
            [] if not zone_name else _lookup_dns(zone_name, "NS")
        )
        if zone_name == "":
            zone_name = None
    authoritative: bool | None = None
    if observed is not None:
        if not observed or not zone_name:
            authoritative = False
        else:
            try:
                authoritative = authoritative_soa_seen(zone_name, observed)
            except Exception:
                authoritative = None
    assigned = [str(value).rstrip(".").lower() for value in (domain.get("nameservers") or [])]
    status = evaluate_delegation(
        domain["connection_type"], assigned, observed, authoritative
    )
    return {
        "category": "delegation",
        "record_type": "NS/SOA",
        "record_name": hostname,
        "expected": assigned if domain["connection_type"] == "ns" else "enclosing zone authority",
        "observed": {"zone_name": zone_name, "nameservers": observed, "authoritative_soa": authoritative},
        "status": status,
        "detail": {
            "present": "Public nameserver delegation and authoritative SOA response are available.",
            "missing": "Nameserver delegation or an authoritative SOA response is not visible yet.",
            "conflict": "Public nameservers do not match the nameservers assigned to this Picho-managed zone.",
            "unavailable": "Nameserver delegation could not be queried reliably.",
        }[status],
    }


def _provider_record_checks(zone_id: str) -> list[dict[str, Any]]:
    records = cloudflare_dns.list_zone_records(zone_id)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        kind = str(record.get("type", "")).upper()
        name = str(record.get("name", "")).rstrip(".").lower()
        if kind in {"A", "AAAA", "CNAME", "MX", "TXT"} and name:
            grouped[(kind, name)].append(record)
    checks: list[dict[str, Any]] = []
    for (kind, name), group in sorted(grouped.items()):
        proxied = any(bool(item.get("proxied")) for item in group)
        if proxied and kind in {"A", "AAAA", "CNAME"}:
            observed_a = _lookup_dns(name, "A")
            observed_aaaa = _lookup_dns(name, "AAAA")
            status = (
                "present" if (observed_a or []) or (observed_aaaa or [])
                else "unavailable" if observed_a is None or observed_aaaa is None
                else "missing"
            )
            observed: Any = {"a": observed_a, "aaaa": observed_aaaa}
            expected: Any = "Cloudflare proxied endpoint"
        else:
            observed = _lookup_dns(name, kind)
            expected_values = []
            for item in group:
                content = str(item.get("content", "")).strip()
                if kind == "MX":
                    expected_values.append(
                        f"{int(item.get('priority', 0))} {content.rstrip('.').lower()}"
                    )
                elif kind == "CNAME":
                    expected_values.append(content.rstrip(".").lower())
                else:
                    expected_values.append(content)
            expected = sorted(set(expected_values))
            status = compare_dns_values(expected, observed, kind)
        checks.append({
            "category": "managed_record",
            "record_type": kind,
            "record_name": name,
            "expected": expected,
            "observed": observed,
            "status": status,
            "detail": (
                "Public DNS matches the record configured in the Cloudflare zone."
                if status == "present" else
                "The public DNS answer is missing, conflicting or temporarily unavailable."
            ),
        })
    return checks


def _mail_checks(tenant_id: str, hostname: str) -> list[dict[str, Any]]:
    with _connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,status,dkim_selector,dkim_public_key,spf_record
                   FROM picho_mail_domains
                   WHERE tenant_id=%s AND domain_name=%s""",
                (tenant_id, hostname),
            )
            mail_domain = cur.fetchone()
    if mail_domain is None:
        return [{
            "category": "mail",
            "record_type": "MX/TXT",
            "record_name": hostname,
            "expected": None,
            "observed": None,
            "status": "not_configured",
            "detail": "No Picho mail-domain service is registered for this domain.",
        }]

    checks: list[dict[str, Any]] = []
    expected_mx = _mail_hostname()
    observed_mx = _lookup_dns(hostname, "MX")
    if not expected_mx:
        mx_status = "not_configured"
    elif observed_mx is None:
        mx_status = "unavailable"
    elif not observed_mx:
        mx_status = "missing"
    else:
        mx_status = "present" if any(
            value.split(" ", 1)[-1] == expected_mx for value in observed_mx
        ) else "conflict"
    checks.append({
        "category": "mail",
        "record_type": "MX",
        "record_name": hostname,
        "expected": expected_mx or None,
        "observed": observed_mx,
        "status": mx_status,
        "detail": "Mail exchanger must include the operator-configured Picho mail hostname.",
    })

    observed_apex_txt = _lookup_dns(hostname, "TXT")
    spf = None if observed_apex_txt is None else [
        value for value in observed_apex_txt if value.lower().startswith("v=spf1")
    ]
    expected_spf = (mail_domain.get("spf_record") or "").strip()
    if observed_apex_txt is None:
        spf_status = "unavailable"
    elif not expected_spf:
        spf_status = "not_configured"
    elif not spf:
        spf_status = "missing"
    elif len(spf) != 1 or not _spf_is_valid(spf) or spf[0].strip() != expected_spf:
        spf_status = "conflict"
    else:
        spf_status = "present"
    checks.append({
        "category": "mail",
        "record_type": "TXT/SPF",
        "record_name": hostname,
        "expected": expected_spf or None,
        "observed": spf,
        "status": spf_status,
        "detail": "Exactly one complete SPF policy must match the configured customer policy.",
    })

    selector = mail_domain.get("dkim_selector") or os.getenv("PICHO_MAIL_DKIM_SELECTOR", "picho")
    dkim_name = selector + "._domainkey." + hostname
    observed_dkim = _lookup_dns(dkim_name, "TXT")
    public_key = (mail_domain.get("dkim_public_key") or "").replace(" ", "")
    if observed_dkim is None:
        dkim_status = "unavailable"
    elif not public_key:
        dkim_status = "not_configured"
    elif not observed_dkim:
        dkim_status = "missing"
    elif len(observed_dkim) != 1 or not dkim_txt_matches(observed_dkim[0], public_key):
        dkim_status = "conflict"
    else:
        dkim_status = "present"
    checks.append({
        "category": "mail",
        "record_type": "TXT/DKIM",
        "record_name": dkim_name,
        "expected": "configured DKIM public key" if public_key else None,
        "observed": observed_dkim,
        "status": dkim_status,
        "detail": "The selector must publish exactly the generated DKIM public key.",
    })

    dmarc_name = "_dmarc." + hostname
    observed_dmarc_all = _lookup_dns(dmarc_name, "TXT")
    dmarc = None if observed_dmarc_all is None else [
        value for value in observed_dmarc_all if value.lower().startswith("v=dmarc1")
    ]
    if observed_dmarc_all is None:
        dmarc_status = "unavailable"
    elif not dmarc:
        dmarc_status = "missing"
    elif len(dmarc) != 1 or not _dmarc_is_valid(dmarc):
        dmarc_status = "conflict"
    else:
        dmarc_status = "present"
    checks.append({
        "category": "mail",
        "record_type": "TXT/DMARC",
        "record_name": dmarc_name,
        "expected": "one valid DMARC policy",
        "observed": dmarc,
        "status": dmarc_status,
        "detail": "Exactly one valid DMARC policy is required; existing policy values are not modified.",
    })
    return checks


def diagnose_domain_connection(
    connection_id: UUID, tenant_id: str | None = None
) -> dict[str, Any] | None:
    with _connect() as db:
        with db.cursor() as cur:
            if tenant_id is None:
                cur.execute(
                    """SELECT id,tenant_id,hostname,site_id,connection_type,status,
                              verification_token,provider_name,provider_zone_id,nameservers
                       FROM picho_domain_connections WHERE id=%s""",
                    (str(connection_id),),
                )
            else:
                cur.execute(
                    """SELECT id,tenant_id,hostname,site_id,connection_type,status,
                              verification_token,provider_name,provider_zone_id,nameservers
                       FROM picho_domain_connections WHERE id=%s AND tenant_id=%s""",
                    (str(connection_id), tenant_id),
                )
            domain = cur.fetchone()
    if domain is None:
        return None

    checks: list[dict[str, Any]] = [_delegation_check(domain)]
    if domain["connection_type"] == "txt":
        token = domain.get("verification_token")
        observed = _lookup_dns("_picho-verification." + domain["hostname"], "TXT")
        if domain["status"] == "disabled":
            ownership_status = "not_configured"
        elif not token:
            ownership_status = "unavailable"
        else:
            ownership_status = compare_dns_values([token], observed)
        checks.append({
            "category": "ownership",
            "record_type": "TXT",
            "record_name": "_picho-verification." + domain["hostname"],
            "expected": "exact Picho ownership challenge",
            "observed": observed,
            "status": ownership_status,
            "detail": "The exact ownership TXT challenge must remain publicly visible.",
        })
        if domain.get("site_id"):
            checks.append(_website_check(domain["hostname"]))
    elif domain["connection_type"] == "ns":
        if domain.get("site_id"):
            checks.append(_website_check(domain["hostname"]))
        if domain.get("provider_name") != "cloudflare" or not domain.get("provider_zone_id"):
            checks.append({
                "category": "provider",
                "record_type": "ZONE",
                "record_name": domain["hostname"],
                "expected": "active Cloudflare zone",
                "observed": None,
                "status": "unavailable",
                "detail": "The assigned Cloudflare zone is not available for read-only diagnostics.",
            })
        else:
            try:
                checks.extend(_provider_record_checks(domain["provider_zone_id"]))
            except cloudflare_dns.CloudflareError:
                checks.append({
                    "category": "provider",
                    "record_type": "ZONE",
                    "record_name": domain["hostname"],
                    "expected": "readable Cloudflare DNS zone",
                    "observed": None,
                    "status": "unavailable",
                    "detail": "Cloudflare DNS records could not be read. No provider changes were attempted.",
                })
    checks.extend(_mail_checks(str(domain["tenant_id"]), domain["hostname"]))
    status = overall_dns_status(checks)
    report = {
        "domain": domain["hostname"],
        "connection_type": domain["connection_type"],
        "connection_status": domain["status"],
        "status": status,
        "checks": checks,
    }
    with _connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO picho_domain_dns_diagnostics
                   (id,tenant_id,domain_connection_id,overall_status,report)
                   VALUES (%s,%s,%s,%s,%s::jsonb)
                   RETURNING checked_at""",
                (str(uuid4()), str(domain["tenant_id"]), str(connection_id),
                 status, json.dumps(report)),
            )
            checked_at = cur.fetchone()["checked_at"]
    return {**report, "checked_at": checked_at}


def list_dns_diagnostic_history(
    connection_id: UUID, tenant_id: str | None = None, limit: int = 20
) -> list[dict[str, Any]] | None:
    with _connect() as db:
        with db.cursor() as cur:
            if tenant_id is None:
                cur.execute(
                    """SELECT id,overall_status,report,checked_at
                       FROM picho_domain_dns_diagnostics
                       WHERE domain_connection_id=%s
                       ORDER BY checked_at DESC LIMIT %s""",
                    (str(connection_id), limit),
                )
            else:
                cur.execute(
                    """SELECT id,overall_status,report,checked_at
                       FROM picho_domain_dns_diagnostics
                       WHERE domain_connection_id=%s AND tenant_id=%s
                       ORDER BY checked_at DESC LIMIT %s""",
                    (str(connection_id), tenant_id, limit),
                )
            return list(cur.fetchall())


@router.get("/api/v1/customer/domain-connections/{connection_id}/dns-diagnostics")
def customer_dns_diagnostics(
    connection_id: UUID, identity: dict = Depends(_customer)
) -> dict[str, Any]:
    result = diagnose_domain_connection(connection_id, identity["tenant_id"])
    if result is None:
        raise HTTPException(404, "domain_connection_not_found")
    return result


@router.get("/api/v1/customer/domain-connections/{connection_id}/dns-diagnostics/history")
def customer_dns_diagnostic_history(
    connection_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    identity: dict = Depends(_customer),
) -> list[dict[str, Any]]:
    result = list_dns_diagnostic_history(connection_id, identity["tenant_id"], limit)
    return result or []


@router.get("/api/v1/admin/domain-connections/{connection_id}/dns-diagnostics")
def operator_dns_diagnostics(
    connection_id: UUID, identity: dict = Depends(_operator)
) -> dict[str, Any]:
    result = diagnose_domain_connection(connection_id)
    if result is None:
        raise HTTPException(404, "domain_connection_not_found")
    return result


@router.get("/api/v1/admin/domain-connections/{connection_id}/dns-diagnostics/history")
def operator_dns_diagnostic_history(
    connection_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    identity: dict = Depends(_operator),
) -> list[dict[str, Any]]:
    return list_dns_diagnostic_history(connection_id, None, limit) or []
