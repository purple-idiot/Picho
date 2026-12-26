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

from app.mail_admin import audit, connect, customer, enqueue_provisioning

router = APIRouter(tags=["mail dns"])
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


def _spf_policy() -> str:
    policy = os.getenv("PICHO_MAIL_SPF_RECORD", "v=spf1 mx -all").strip()
    if not _spf_is_valid([policy]):
        raise HTTPException(503, "mail_spf_policy_invalid")
    return policy


def _dmarc_policy() -> str:
    policy = os.getenv("PICHO_MAIL_DMARC_RECORD", "v=DMARC1; p=none; adkim=r; aspf=r").strip()
    if not _dmarc_is_valid([policy]):
        raise HTTPException(503, "mail_dmarc_policy_invalid")
    return policy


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
                if not row["verification_token"]:
                    raise HTTPException(409, "mail_dns_challenge_not_created")
                expires = row["verification_expires_at"]
                if not expires or expires < datetime.now(timezone.utc):
                    raise HTTPException(409, "mail_dns_challenge_expired")
                record_name = "_picho-mail-verification." + row["domain_name"]
                expected = "picho-mail-verification=" + row["verification_token"]
                if expected not in txt_values(record_name):
                    return {
                        "domain": row["domain_name"],
                        "status": "incomplete",
                        "verified": False,
                        "checks": {"ownership": {"ok": False, "detail": "Mail ownership TXT record not found."}},
                    }
                audit(cur, who, "domain_verified", domain_id)

            if row["status"] not in ("verified", "active"):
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

@router.get("/api/v1/customer/mail/domains/{domain_id}/dns/records")
def mail_dns_records(domain_id: UUID, who=Depends(customer)):
    """Return the exact DNS records to publish; never expose DKIM private material."""
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT domain_name, status, verification_token,
                          dkim_selector, dkim_public_key, dkim_status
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

    records.append({
        "type": "TXT", "name": name, "value": _spf_policy(),
        "purpose": "SPF baseline; add every legitimate sender before enforcing -all.",
    })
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
                """SELECT domain_name, status, dkim_selector, dkim_public_key
                   FROM picho_mail_domains WHERE id=%s AND tenant_id=%s""",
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
