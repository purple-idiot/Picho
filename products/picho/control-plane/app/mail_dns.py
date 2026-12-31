"""Tenant-scoped mail-domain verification, DNS guidance and DKIM key custody."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
from datetime import datetime, timezone
from uuid import UUID

import dns.exception
import dns.resolver
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.mail_admin import DOMAIN, audit, connect, customer, enqueue_provisioning
from app import cloudflare_dns, brevo_domains, dmarc_policy

router = APIRouter(tags=["mail dns"])


class CloudflareDnsTestIn(BaseModel):
    domain_name: str = Field(min_length=3, max_length=253)
SELECTOR_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def dkim_txt_matches(record: str, expected_public_key: str) -> bool:
    """Match a DKIM TXT RR, including DNS providers' split quoted strings."""
    tags = {}
    for item in record.strip('"').split(";"):
        if "=" in item:
            key, value = item.split("=", 1)
            tags[key.strip().lower()] = value.strip().replace(" ", "")
    return (
        tags.get("v", "").upper() == "DKIM1"
        and bool(expected_public_key)
        and tags.get("p", "") == expected_public_key
    )


def txt_values(name: str) -> list[str]:
    try:
        answers = dns.resolver.resolve(name, "TXT", lifetime=5)
        return [b"".join(item.strings).decode("utf-8", "replace") for item in answers]
    except (dns.exception.DNSException, OSError):
        return []


def _spf_is_valid(records: list[str]) -> bool:
    if len(records) != 1:
        return False
    fields = records[0].lower().split()
    return len(fields) >= 2 and fields[0] == "v=spf1" and fields[-1] in ("-all", "~all", "?all")


def _dmarc_is_valid(records: list[str]) -> bool:
    if len(records) != 1:
        return False
    tags = {}
    for item in records[0].split(";"):
        if "=" in item:
            key, value = item.split("=", 1)
            tags[key.strip().lower()] = value.strip().lower()
    return tags.get("v") == "dmarc1" and tags.get("p") in ("none", "quarantine", "reject")


def _mail_hostname() -> str:
    return os.getenv("PICHO_MAIL_HOSTNAME", "").strip().rstrip(".").lower()


class SPFPolicyIn(BaseModel):
    record: str = Field(min_length=10, max_length=2048)


def _validate_spf_policy(policy: str) -> str:
    value = policy.strip()
    if not _spf_is_valid([value]) or len(value.split()) > 20:
        raise HTTPException(422, "mail_spf_policy_invalid")
    tokens = [token.lower() for token in value.split()]
    if tokens.count("v=spf1") != 1:
        raise HTTPException(422, "mail_spf_policy_invalid")
    # RFC 7208 section 4.6.4: only these mechanisms/modifiers consume
    # the ten-term DNS-lookup budget. Strip the qualifier before parsing so
    # "-all" is never mistaken for the "a" mechanism.
    lookup_count = 0
    for token in tokens[1:]:
        term = token[1:] if token[:1] in ("+", "-", "~", "?") else token
        if term in ("a", "mx", "ptr") or term.startswith(("a:", "a/", "mx:", "mx/", "ptr:")):
            lookup_count += 1
        elif term.startswith(("include:", "exists:", "redirect=")):
            lookup_count += 1
    if lookup_count > 10:
        raise HTTPException(422, "mail_spf_lookup_limit_exceeded")
    return value


@router.put("/api/v1/customer/mail/domains/{domain_id}/dns/spf")
def configure_customer_spf(domain_id: UUID, req: SPFPolicyIn, who=Depends(customer)):
    """Store the customer complete SPF policy; never infer external senders."""
    policy = _validate_spf_policy(req.record)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_domains SET spf_record=%s, updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s RETURNING domain_name""",
                (policy, domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            audit(cur, who, "mail_spf_policy_configured", domain_id,
                  {"policy_configured": True})
    return {"status": "configured", "domain": domain["domain_name"],
            "record_name": domain["domain_name"], "record_value": policy}


def _dmarc_policy() -> str:
    policy = os.getenv("PICHO_MAIL_DMARC_RECORD", "v=DMARC1; p=none; adkim=r; aspf=r").strip()
    if not _dmarc_is_valid([policy]):
        raise HTTPException(503, "mail_dmarc_policy_invalid")
    return policy


@router.post("/api/v1/customer/mail/cloudflare-test")
def test_customer_cloudflare_dns(req: CloudflareDnsTestIn, who=Depends(customer)):
    """Create one harmless, isolated test MX in the tenant's exact assigned zone."""
    name = req.domain_name.strip().lower().rstrip(".")
    if not DOMAIN.fullmatch(name):
        raise HTTPException(422, "invalid_domain_name")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT m.id AS mail_domain_id,d.provider_name,d.provider_zone_id,
                          d.hostname,d.connection_type,d.status
                   FROM picho_domain_connections d
                   JOIN picho_mail_domains m
                     ON m.tenant_id=d.tenant_id AND m.domain_name=d.hostname
                   WHERE d.tenant_id=%s AND d.hostname=%s
                     AND d.connection_type='ns' AND d.status='active'
                   ORDER BY m.created_at DESC LIMIT 1""",
                (who["tenant_id"], name),
            )
            connection = cur.fetchone()
            if not connection or connection["provider_name"] != "cloudflare" or not connection["provider_zone_id"]:
                raise HTTPException(409, "customer_cloudflare_zone_not_assigned")
            zone_id = str(connection["provider_zone_id"])
            try:
                zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
                if (str(zone.get("id") or "") != zone_id
                    or str(zone.get("name") or "").rstrip(".").lower() != name
                    or zone.get("status") != "active"):
                    raise HTTPException(409, "customer_cloudflare_zone_identity_mismatch")
                record_name = "_picho-cloudflare-test." + name
                result = cloudflare_dns.create_zone_record(zone_id, {
                    "type": "MX", "name": record_name,
                    "content": "picho-cloudflare-test.invalid.",
                    "priority": 65535, "proxied": False,
                })
            except cloudflare_dns.CloudflareError as exc:
                status = 409 if "conflict" in str(exc) else 503
                raise HTTPException(status, str(exc)) from exc
            audit(cur, who, "cloudflare_dns_test_record_created", connection["mail_domain_id"],
                  {"record_type": "MX", "record_name": record_name, "zone_id": zone_id,
                   "created": bool(result.get("created"))})
    record = result.get("record") or {}
    cloudflare_status = "created" if result.get("created") else "already_exists"
    brevo_status = "connected"
    try:
        # Read-only credential/connectivity check. Does not register a sender domain.
        brevo_domains._brevo_request("GET", "/account")
    except brevo_domains.BrevoError as exc:
        brevo_status = exc.code
    return {
        "cloudflare": {
            "status": cloudflare_status, "zone_id": zone_id, "zone_name": name,
            "type": "MX", "record_name": record_name,
            "record_value": record.get("content") or "picho-cloudflare-test.invalid.",
            "priority": 65535,
        },
        "brevo": {"status": brevo_status, "tested": True, "registration_created": False},
    }


@router.post("/api/v1/customer/mail/domains/{domain_id}/dns/challenge")
def create_mail_dns_challenge(domain_id: UUID, who=Depends(customer)):
    token = secrets.token_urlsafe(32)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name,status FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s""",
                (domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            # Existing website-domain ownership is authoritative for this tenant.
            # Do not rotate or request a second TXT challenge for verified domains.
            if domain["status"] in ("verified", "active"):
                return {
                    "status": domain["status"],
                    "verified": True,
                    "domain_name": domain["domain_name"],
                    "ownership_source": "existing_picho_domain_verification",
                }
            if domain["status"] != "pending":
                raise HTTPException(409, "mail_domain_not_pending")
            cur.execute(
                """UPDATE picho_mail_domains
                   SET verification_token=%s,
                       verification_expires_at=NOW()+INTERVAL '24 hours',
                       dns_status='pending', dns_checked_at=NULL,
                       dns_report='{}'::jsonb, updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s AND status='pending'
                   RETURNING domain_name""",
                (token, domain_id, who["tenant_id"]),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(409, "mail_domain_not_pending")
            audit(cur, who, "domain_verification_challenge", domain_id)
    hostname = row["domain_name"]
    return {
        "status": "pending",
        "verified": False,
        "record_type": "TXT",
        "record_name": "_picho-mail-verification." + hostname,
        "record_value": "picho-mail-verification=" + token,
        "expires_in_hours": 24,
    }


@router.post("/api/v1/customer/mail/domains/{domain_id}/dns/verify")
def verify_mail_domain(domain_id: UUID, who=Depends(customer)):
    """Verify ownership and every required mail DNS record in one operation."""
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name, status, verification_token, verification_expires_at
                   FROM picho_mail_domains WHERE id=%s AND tenant_id=%s""",
                (domain_id, who["tenant_id"]),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "mail_domain_not_found")

            # Website-domain verification is reusable only inside the same tenant.
            cur.execute(
                """SELECT 1 FROM picho_domains
                   WHERE tenant_id=%s AND hostname=%s AND status='verified'
                   LIMIT 1""",
                (who["tenant_id"], row["domain_name"]),
            )
            website_ownership_verified = cur.fetchone() is not None
            ownership_verified = row["status"] in ("verified", "active") or website_ownership_verified

            if not ownership_verified:
                expires = row["verification_expires_at"]
                challenge_is_current = bool(
                    row["verification_token"]
                    and expires
                    and expires >= datetime.now(timezone.utc)
                )
                if challenge_is_current:
                    record_name = "_picho-mail-verification." + row["domain_name"]
                    expected = "picho-mail-verification=" + row["verification_token"]
                    ownership_verified = expected in txt_values(record_name)
                    if ownership_verified:
                        audit(cur, who, "domain_verified", domain_id)

            if ownership_verified and row["status"] not in ("verified", "active"):
                cur.execute(
                    """UPDATE picho_mail_domains
                       SET status='verified', verification_token=NULL,
                           verification_expires_at=NULL, updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s""",
                    (domain_id, who["tenant_id"]),
                )

    # Ownership is only one gate. The returned overall result is ready only
    # after MX, SPF, DKIM and DMARC also pass.
    return mail_dns_status(domain_id, who)

@router.post("/api/v1/customer/mail/domains/{domain_id}/dns/propagate")
def propagate_initial_mail_dns(domain_id: UUID, who=Depends(customer)):
    """Publish the initial Picho DNS baseline once; never reconcile customer edits."""
    if os.getenv("PICHO_MAIL_SERVICE_ENABLED", "false").strip().lower() != "true":
        raise HTTPException(503, "mail_service_not_enabled")
    # MX publication is an externally visible routing change. Require an
    # explicit operator readiness attestation after public SMTP ingress,
    # firewall/OCI rules, listener health and outbound-delivery qualification.
    if os.getenv("PICHO_MAIL_INBOUND_READY", "false").strip().lower() != "true":
        raise HTTPException(503, "mail_inbound_readiness_not_approved")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name, status, dkim_selector, dkim_public_key,
                          spf_record, dns_initial_propagated
                   FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            if domain["dns_initial_propagated"]:
                return {"status": "already_propagated", "changed": False,
                        "message": "Initial DNS publication already completed; customer DNS edits are left untouched."}
            if domain["status"] not in ("verified", "active"):
                raise HTTPException(409, "mail_domain_ownership_not_verified")
            if not domain["dkim_selector"] or not domain["dkim_public_key"]:
                raise HTTPException(409, "mail_dkim_not_configured")
            if not domain["spf_record"]:
                raise HTTPException(409, "customer_spf_policy_not_configured")

            try:
                cur.execute(
                    """SELECT provider_name,provider_zone_id,hostname,connection_type,status
                       FROM picho_domain_connections
                       WHERE tenant_id=%s AND hostname=%s""",
                    (who["tenant_id"], domain["domain_name"]),
                )
                connection = cur.fetchone()
                if not connection or connection["connection_type"] != "ns" or connection["provider_name"] != "cloudflare" or not connection["provider_zone_id"]:
                    raise HTTPException(409, "customer_cloudflare_zone_not_assigned")
                zone_id = str(connection["provider_zone_id"])
                zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
                name = domain["domain_name"].rstrip(".").lower()
                if str(zone.get("id") or "") != zone_id or str(zone.get("name") or "").rstrip(".").lower() != name or zone.get("status") != "active":
                    raise HTTPException(409, "customer_cloudflare_zone_identity_mismatch")
                mail_host = _mail_hostname()
                if not mail_host:
                    raise HTTPException(503, "mail_hostname_not_configured")
                initial = [
                    {"type": "MX", "name": name, "content": mail_host + ".", "priority": 10, "proxied": False},
                    {"type": "TXT", "name": name, "content": domain["spf_record"], "proxied": False},
                    {"type": "TXT", "name": domain["dkim_selector"] + "._domainkey." + name,
                     "content": "v=DKIM1; k=rsa; p=" + domain["dkim_public_key"], "proxied": False},
                ]
                published = [cloudflare_dns.create_zone_record(zone_id, item) for item in initial]
                # DMARC is special: preserve the customer's existing policy and
                # merge only the required aggregate-reporting destination.
                dmarc = dmarc_policy.ensure_standard_dmarc(zone_id, name)
                published.append({
                    "created": dmarc["publication_status"] == "created",
                    "record": {
                        "id": dmarc.get("provider_record_id"),
                        "type": "TXT",
                        "name": dmarc["record_name"],
                        "content": dmarc["record_value"],
                    },
                })
            except (cloudflare_dns.CloudflareError, dmarc_policy.DmarcPolicyError) as exc:
                detail = str(exc)
                status = 409 if isinstance(exc, dmarc_policy.DmarcPolicyError) or "conflict" in detail else 503
                raise HTTPException(status, detail) from exc

            cur.execute(
                """UPDATE picho_mail_domains
                   SET dns_initial_propagated=TRUE, dns_initial_propagated_at=NOW(),
                       dns_publication_records=%s::jsonb, updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s AND dns_initial_propagated=FALSE""",
                (json.dumps([
                    {"id": item["record"].get("id"), "type": item["record"].get("type"),
                     "name": item["record"].get("name"), "content": item["record"].get("content"),
                     "priority": item["record"].get("priority")}
                    for item in published if item.get("created") and item.get("record", {}).get("id")
                ]), domain_id, who["tenant_id"]),
            )
            audit(cur, who, "mail_dns_initially_propagated", domain_id,
                  {"record_types": ["MX", "TXT", "TXT", "TXT"]})
    return {"status": "propagated", "changed": any(item["created"] for item in published),
            "records": [{"type": item["record"]["type"], "name": item["record"]["name"],
                         "created": item["created"]} for item in published],
            "message": "Initial defaults published. Future customer DNS edits will never be restored or overwritten."}


@router.get("/api/v1/customer/mail/domains/{domain_id}/dns/records")
def mail_dns_records(domain_id: UUID, who=Depends(customer)):
    """Return the exact DNS records to publish; never expose DKIM private material."""
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name, status, verification_token,
                          dkim_selector, dkim_public_key, dkim_status, spf_record
                   FROM picho_mail_domains WHERE id=%s AND tenant_id=%s""",
                (domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")

    name = domain["domain_name"]
    records = []
    warnings = []
    if domain["verification_token"]:
        records.append({
            "type": "TXT",
            "name": "_picho-mail-verification." + name,
            "value": "picho-mail-verification=" + domain["verification_token"],
            "purpose": "Prove domain ownership; expires after 24 hours.",
        })

    mail_host = _mail_hostname()
    if mail_host:
        records.append({
            "type": "MX", "name": name, "priority": 10,
            "value": mail_host + ".", "purpose": "Route inbound mail to Picho.",
        })
    else:
        warnings.append("Mail hostname is not configured by the operator; MX record cannot be generated.")

    if domain["spf_record"]:
        records.append({
            "type": "TXT", "name": name, "value": domain["spf_record"],
            "purpose": "Customer-configured SPF policy, including authorised external senders.",
        })
    else:
        warnings.append("Configure the complete customer-specific SPF policy, including all external senders, before publishing SPF.")
    records.append({
        "type": "TXT", "name": "_dmarc." + name,
        "value": _dmarc_policy(),
        "purpose": "DMARC monitoring baseline; review reports before tightening policy.",
    })

    if domain["dkim_public_key"]:
        selector = domain["dkim_selector"]
        records.append({
            "type": "TXT", "name": selector + "._domainkey." + name,
            "value": "v=DKIM1; k=rsa; p=" + domain["dkim_public_key"],
            "purpose": "DKIM public key; the private key is never returned.",
        })
    else:
        warnings.append("Generate a DKIM key to add the selector._domainkey TXT record.")

    return {
        "domain": name,
        "ownership": domain["status"],
        "dkim_status": domain["dkim_status"],
        "records": records,
        "warnings": warnings,
        "note": "Publish exactly one SPF TXT policy at the domain apex. DNS changes may take time to propagate.",
    }


@router.get("/api/v1/customer/mail/domains/{domain_id}/dns/status")
def mail_dns_status(domain_id: UUID, who=Depends(customer)):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT m.domain_name, m.status, m.dkim_selector, m.dkim_public_key,
                          c.provider_zone_id, c.provider_name, c.hostname AS connection_hostname,
                          c.connection_type, c.status AS connection_status
                   FROM picho_mail_domains m
                   LEFT JOIN picho_domain_connections c
                     ON c.tenant_id=m.tenant_id AND c.hostname=m.domain_name
                   WHERE m.id=%s AND m.tenant_id=%s""",
                (domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")

    name = domain["domain_name"]
    ownership_source = "mail_domain"
    if domain["status"] not in ("verified", "active"):
        # Reconcile a previously registered pending Mail domain against the
        # same tenant's already verified website domain without a second TXT.
        with connect() as db:
            with db.cursor() as cur:
                cur.execute(
                    """SELECT 1 FROM picho_domains
                       WHERE tenant_id=%s AND hostname=%s AND status='verified'
                       LIMIT 1""",
                    (who["tenant_id"], name),
                )
                if cur.fetchone():
                    cur.execute(
                        """UPDATE picho_mail_domains
                           SET status='verified', verification_token=NULL,
                               verification_expires_at=NULL, updated_at=NOW()
                           WHERE id=%s AND tenant_id=%s""",
                        (domain_id, who["tenant_id"]),
                    )
                    ownership_source = "existing_picho_domain_verification"
                    domain["status"] = "verified"
    # Read the exact assigned Cloudflare zone as well as public DNS. The API
    # view proves publication; public DNS remains the readiness gate.
    provider_records = []
    provider_error = None
    zone_id = str(domain.get("provider_zone_id") or "").strip()
    if domain.get("connection_type") == "ns" and domain.get("provider_name") == "cloudflare" and zone_id:
        try:
            zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
            if str(zone.get("name") or "").rstrip(".").lower() != name:
                raise cloudflare_dns.CloudflareError("cloudflare_zone_hostname_mismatch")
            provider_records = cloudflare_dns.list_zone_records(zone_id)
        except cloudflare_dns.CloudflareError as exc:
            provider_error = str(exc)
    elif domain.get("connection_type") == "ns":
        # NS-managed domains must have the exact Cloudflare zone assigned.
        provider_error = "cloudflare_zone_not_assigned_to_domain"
    # TXT-managed domains deliberately keep DNS at the customer's provider.
    # A missing Cloudflare zone is expected and must not fail mail readiness.

    def provider_values(record_type: str, owner: str) -> list[str]:
        return [
            str(item.get("content") or "").strip()
            for item in provider_records
            if str(item.get("type") or "").upper() == record_type
            and str(item.get("name") or "").rstrip(".").lower() == owner
        ]

    mx_values = []
    try:
        mx_values = sorted({
            str(answer.exchange).rstrip(".").lower()
            for answer in dns.resolver.resolve(name, "MX", lifetime=5)
        })
    except (dns.exception.DNSException, OSError):
        pass

    spf = [value for value in txt_values(name) if value.lower().startswith("v=spf1")]
    dmarc = [value for value in txt_values("_dmarc." + name) if value.lower().startswith("v=dmarc1")]
    selector = domain["dkim_selector"] or os.getenv("PICHO_MAIL_DKIM_SELECTOR", "picho")
    dkim_records = txt_values(selector + "._domainkey." + name)
    expected_public_key = (domain["dkim_public_key"] or "").replace(" ", "")
    dkim = [value for value in dkim_records if dkim_txt_matches(value, expected_public_key)]
    expected_mx = _mail_hostname()
    cloudflare_view = {
        "ok": provider_error is None,
        "available": provider_error is None,
        "error": provider_error,
        "mx": provider_values("MX", name),
        "spf": [v for v in provider_values("TXT", name) if v.lower().startswith("v=spf1")],
        "dkim": [v for v in provider_values("TXT", selector + "._domainkey." + name) if dkim_txt_matches(v, expected_public_key)],
        "dmarc": [v for v in provider_values("TXT", "_dmarc." + name) if v.lower().startswith("v=dmarc1")],
    }

    checks = {
        "ownership": {
            "ok": domain["status"] in ("verified", "active"),
            "detail": "Domain ownership TXT challenge",
        },
        "mx": {
            "ok": bool(expected_mx and expected_mx in mx_values),
            "expected": expected_mx or None,
            "observed": mx_values,
        },
        "spf": {
            "ok": _spf_is_valid(spf),
            "observed": spf,
            "detail": "Exactly one syntactically complete SPF policy is required.",
        },
        "dkim": {
            "ok": bool(dkim),
            "selector": selector,
            "observed": dkim,
        },
        "dmarc": {
            "ok": _dmarc_is_valid(dmarc),
            "observed": dmarc,
            "detail": "Exactly one DMARC policy with p=none, quarantine or reject is required.",
        },
    }
    # Cloudflare is a required provider-side check only for NS-managed zones.
    # TXT-managed domains are evaluated exclusively from their public DNS.
    if domain.get("connection_type") == "ns":
        checks["cloudflare"] = cloudflare_view
    ready = all(check["ok"] for check in checks.values())
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_mail_domains
                   SET dns_status=%s, dns_checked_at=NOW(),
                       dns_report=%s::jsonb, updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s""",
                ("verified" if ready else "degraded", json.dumps(checks), domain_id, who["tenant_id"]),
            )
    return {
        "domain": name,
        "status": "verified" if ready else "incomplete",
        "verified": ready,
        "ownership_source": ownership_source,
        "checks": checks,
    }


def _dkim_encryption_key() -> bytes:
    encoded = os.getenv("PICHO_MAIL_DKIM_ENCRYPTION_KEY", "")
    try:
        encoded_bytes = encoded.encode("ascii")
        key = base64.b64decode(encoded_bytes + b"=" * ((4 - len(encoded_bytes) % 4) % 4), altchars=b"-_", validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise HTTPException(503, "mail_dkim_encryption_key_invalid") from exc
    if len(key) != 32:
        raise HTTPException(503, "mail_dkim_encryption_key_not_configured")
    return key


@router.post("/api/v1/customer/mail/domains/{domain_id}/dkim")
def create_mail_dkim_key(domain_id: UUID, who=Depends(customer)):
    key = _dkim_encryption_key()
    selector = os.getenv("PICHO_MAIL_DKIM_SELECTOR", "picho")
    if not SELECTOR_PATTERN.fullmatch(selector):
        raise HTTPException(503, "mail_dkim_selector_invalid")

    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name, dkim_selector, dkim_public_key, dkim_status
                   FROM picho_mail_domains
                   WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (domain_id, who["tenant_id"]),
            )
            domain = cur.fetchone()
            if not domain:
                raise HTTPException(404, "mail_domain_not_found")
            if domain["dkim_public_key"]:
                return {
                    "status": domain["dkim_status"],
                    "selector": domain["dkim_selector"],
                    "record_name": domain["dkim_selector"] + "._domainkey." + domain["domain_name"],
                    "record_value": "v=DKIM1; k=rsa; p=" + domain["dkim_public_key"],
                }

            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            private_pem = private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            public_der = private.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.PKCS1,
            )
            public_key = base64.b64encode(public_der).decode("ascii")
            nonce = secrets.token_bytes(12)
            ciphertext = AESGCM(key).encrypt(nonce, private_pem, domain["domain_name"].encode())
            nonce_b64 = base64.b64encode(nonce).decode("ascii")
            ciphertext_b64 = base64.b64encode(ciphertext).decode("ascii")

            cur.execute(
                """UPDATE picho_mail_domains
                   SET dkim_selector=%s, dkim_public_key=%s,
                       dkim_private_key_nonce=%s, dkim_private_key_ciphertext=%s,
                       dkim_status='queued', updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s""",
                (selector, public_key, nonce_b64, ciphertext_b64, domain_id, who["tenant_id"]),
            )
            audit(cur, who, "domain_dkim_key_generated", domain_id, {"selector": selector})
            enqueue_provisioning(cur, who["tenant_id"], "domain_dkim_configure", domain_id, {
                "domain_name": domain["domain_name"],
                "selector": selector,
                "public_key": public_key,
                "private_key_nonce": nonce_b64,
                "private_key_ciphertext": ciphertext_b64,
            })

    return {
        "status": "queued",
        "selector": selector,
        "record_name": selector + "._domainkey." + domain["domain_name"],
        "record_value": "v=DKIM1; k=rsa; p=" + public_key,
    }
