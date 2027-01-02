"""Brevo sender-domain registration and DNS preparation (PH-DOMAIN-09)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from app.auth import current_identity
from app.mail_admin import connect, customer
from app import cloudflare_dns, dmarc_policy

router = APIRouter(tags=["Brevo sender domains"])
BREVO_API = "https://api.brevo.com/v3"


class BrevoError(RuntimeError):
    def __init__(self, code: str, status_code: int | None = None):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def _brevo_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call Brevo with a dedicated API key; never include credentials in errors."""
    key = os.getenv("PICHO_BREVO_API_KEY", "").strip()
    if not key:
        raise BrevoError("brevo_api_key_not_configured")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        BREVO_API + path,
        data=body,
        method=method,
        headers={
            "api-key": key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        # Do not echo provider response bodies; they may contain account data.
        if exc.code == 404:
            raise BrevoError("brevo_domain_not_found", 404) from exc
        if exc.code in (401, 403):
            raise BrevoError("brevo_api_authentication_failed", exc.code) from exc
        if exc.code == 409:
            raise BrevoError("brevo_domain_conflict", 409) from exc
        if exc.code == 429:
            raise BrevoError("brevo_rate_limited", 429) from exc
        raise BrevoError("brevo_api_request_failed", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BrevoError("brevo_api_unavailable") from exc
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrevoError("brevo_invalid_response") from exc
    if not isinstance(parsed, dict):
        raise BrevoError("brevo_invalid_response")
    return parsed


def _domain_config(domain_name: str) -> dict[str, Any]:
    path = "/senders/domains/" + urllib.parse.quote(domain_name, safe="")
    return _brevo_request("GET", path)


def _register_or_reuse(domain_name: str) -> dict[str, Any]:
    """GET first for idempotency; create only when Brevo confirms the domain is absent."""
    try:
        return _domain_config(domain_name)
    except BrevoError as exc:
        if exc.status_code != 404:
            raise
    created = _brevo_request("POST", "/senders/domains", {"name": domain_name})
    # Creation returns the DNS instructions. Read the configuration endpoint on
    # later status checks; preserve the original create response if config lags.
    return created


def _record_fqdn(host_name: str, domain_name: str) -> str:
    host = host_name.strip().rstrip(".").lower()
    domain = domain_name.strip().rstrip(".").lower()
    if host in ("", "@"):
        return domain
    if host == domain or host.endswith("." + domain):
        return host
    return host + "." + domain


def normalize_brevo_dns_records(domain_name: str, records: Any) -> list[dict[str, str]]:
    """Validate provider DNS instructions and convert relative owners to FQDNs."""
    if records is None:
        return []
    if not isinstance(records, dict):
        raise BrevoError("brevo_dns_records_invalid")
    normalized: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for label, item in records.items():
        # Brevo may include optional null fields (for example dkim_record)
        # alongside the active CNAME/TXT instructions. Ignore null entries,
        # but reject malformed non-null records rather than guessing.
        if item is None:
            continue
        if not isinstance(item, dict):
            raise BrevoError("brevo_dns_record_invalid")
        record_type = str(item.get("type", "")).upper()
        host_name = item.get("host_name", item.get("hostName", ""))
        value = item.get("value")
        if record_type not in {"TXT", "CNAME"} or not isinstance(host_name, str) or not isinstance(value, str) or not value.strip():
            raise BrevoError("brevo_dns_record_invalid")
        owner = _record_fqdn(host_name, domain_name)
        if owner != domain_name and not owner.endswith("." + domain_name):
            raise BrevoError("brevo_dns_owner_outside_domain")
        entry = {
            "label": str(label),
            "type": record_type,
            "name": owner,
            "value": value.strip(),
            "provider_status": "verified" if item.get("status") is True else "pending",
        }
        identity = (entry["type"], entry["name"], entry["value"])
        if identity not in seen:
            seen.add(identity)
            normalized.append(entry)
    return normalized


def _domain_context(domain_id: UUID, tenant_id: str) -> dict[str, Any]:
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT m.id AS mail_domain_id,m.tenant_id,m.domain_name,m.status AS mail_status,
                          m.dns_initial_propagated,
                          d.id AS connection_id,d.connection_type,d.status AS connection_status,
                          d.provider_name,d.provider_zone_id
                   FROM picho_mail_domains m
                   JOIN picho_domain_connections d
                     ON d.tenant_id=m.tenant_id AND d.hostname=m.domain_name
                   WHERE m.id=%s AND m.tenant_id=%s""",
                (str(domain_id), tenant_id),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "mail_domain_connection_not_found")
    if row["mail_status"] not in ("verified", "active"):
        raise HTTPException(409, "mail_domain_ownership_not_verified")
    if row["connection_status"] != "active":
        raise HTTPException(409, "domain_connection_not_active")
    if row["connection_type"] not in ("ns", "txt"):
        raise HTTPException(409, "unsupported_domain_connection_type")
    if row["connection_type"] == "ns" and (
        row.get("provider_name") != "cloudflare" or not row.get("provider_zone_id")
    ):
        raise HTTPException(409, "cloudflare_zone_not_provisioned")
    return row


def _require_ns_managed(context: dict[str, Any]) -> None:
    """Brevo sender registration is restricted to active NS-managed domains."""
    if context.get("connection_type") != "ns":
        raise HTTPException(409, "brevo_requires_ns_managed_domain")


def _prepare_dns(context: dict[str, Any], records: list[dict[str, str]]) -> tuple[str, list[dict[str, Any]]]:
    """Prepare Brevo records and the standard DMARC policy without unsafe overwrites."""
    domain_name = context["domain_name"].strip().rstrip(".").lower()
    dmarc_owner = "_dmarc." + domain_name
    provider_dmarc = [
        record for record in records
        if record.get("type") == "TXT" and record.get("name") == dmarc_owner
    ]
    other_records = [record for record in records if record not in provider_dmarc]

    if context["connection_type"] == "txt":
        results = [
            {**record, "publication_status": "customer_action_required"}
            for record in other_records
        ]
        if len(provider_dmarc) > 1:
            return "conflict", results + [{
                "type": "TXT", "name": dmarc_owner,
                "publication_status": "conflict_requires_review",
                "error_code": "dmarc_multiple_provider_records_requires_review",
            }]
        try:
            dmarc_result = dmarc_policy.inspect_external_dmarc(
                domain_name,
                provider_dmarc[0]["value"] if provider_dmarc else None,
            )
            results.append({
                "type": "TXT", "name": dmarc_owner,
                "value": dmarc_result["record_value"],
                "publication_status": dmarc_result["publication_status"],
            })
        except dmarc_policy.DmarcPolicyError as exc:
            return "conflict", results + [{
                "type": "TXT", "name": dmarc_owner,
                "publication_status": "conflict_requires_review",
                "error_code": str(exc),
            }]
        return "instructions_required", results

    if len(provider_dmarc) > 1:
        return "conflict", [{
            "type": "TXT", "name": dmarc_owner,
            "publication_status": "conflict_requires_review",
            "error_code": "dmarc_multiple_provider_records_requires_review",
        }]

    # Confirm the assigned zone is the exact customer domain before any
    # Brevo TXT publication. Never rely on the process-wide anchor zone.
    try:
        zone = cloudflare_dns._zone_request(
            "GET", str(context["provider_zone_id"])
        ).get("result") or {}
        if (
            str(zone.get("id") or "") != str(context["provider_zone_id"])
            or str(zone.get("name") or "").rstrip(".").lower() != domain_name
            or zone.get("status") != "active"
        ):
            raise cloudflare_dns.CloudflareError("cloudflare_zone_identity_mismatch")
    except cloudflare_dns.CloudflareError as exc:
        return "conflict", [{
            "type": "TXT", "name": domain_name,
            "publication_status": "conflict_requires_review",
            "error_code": str(exc),
        }]

    results: list[dict[str, Any]] = []
    has_conflict = False
    for record in other_records:
        try:
            outcome = cloudflare_dns.create_zone_record(
                context["provider_zone_id"],
                {
                    "type": record["type"],
                    "name": record["name"],
                    "content": record["value"],
                    "ttl": 1,
                    "proxied": False,
                },
            )
            results.append({
                **record,
                "publication_status": "reused_exact" if not outcome["created"] else "created",
                "provider_record_id": (outcome.get("record") or {}).get("id"),
            })
        except cloudflare_dns.CloudflareError as exc:
            has_conflict = True
            results.append({
                **record,
                "publication_status": "conflict_requires_review",
                "error_code": str(exc),
            })

    if len(provider_dmarc) > 1:
        has_conflict = True
        results.append({
            "type": "TXT", "name": dmarc_owner,
            "publication_status": "conflict_requires_review",
            "error_code": "dmarc_multiple_provider_records_requires_review",
        })
    else:
        try:
            dmarc_result = dmarc_policy.ensure_standard_dmarc(
                context["provider_zone_id"],
                domain_name,
                provider_dmarc[0]["value"] if provider_dmarc else None,
            )
            results.append({
                "type": "TXT", "name": dmarc_owner,
                "value": dmarc_result["record_value"],
                "publication_status": dmarc_result["publication_status"],
                "provider_record_id": dmarc_result.get("provider_record_id"),
            })
        except (dmarc_policy.DmarcPolicyError, cloudflare_dns.CloudflareError) as exc:
            has_conflict = True
            results.append({
                "type": "TXT", "name": dmarc_owner,
                "publication_status": "conflict_requires_review",
                "error_code": str(exc),
            })
    return ("conflict" if has_conflict else "prepared"), results


def _prepare_dns_serialized(
    context: dict[str, Any],
    records: list[dict[str, str]],
) -> tuple[str, list[dict[str, Any]]]:
    """Serialize per-mail-domain DMARC inspection and publication across workers."""
    domain_id = context.get("mail_domain_id")
    if not domain_id:
        return _prepare_dns(context, records)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("picho-dmarc:" + str(domain_id),),
            )
            return _prepare_dns(context, records)



def _save_registration(
    context: dict[str, Any],
    provider_response: dict[str, Any],
    records: list[dict[str, str]],
    publication_status: str,
    published_records: list[dict[str, Any]],
    actor: str,
) -> dict[str, Any]:
    raw_provider_domain_id = provider_response.get("id")
    # Brevo's domain-configuration GET response omits the create-response ID.
    # SQL NULL preserves an existing ID on conflict and remains unique-safe.
    provider_domain_id = str(raw_provider_domain_id) if raw_provider_domain_id is not None else None
    provider_domain_name = str(provider_response.get("domain_name") or provider_response.get("domain") or context["domain_name"]).lower()
    verified = provider_response.get("verified") is True
    authenticated = provider_response.get("authenticated") is True
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO picho_brevo_sender_domains
                   (id,tenant_id,mail_domain_id,domain_connection_id,brevo_domain_id,
                    provider_domain_name,verified,authenticated,registration_status,
                    dns_publication_status,dns_records,created_by,updated_by)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'registered',%s,%s::jsonb,%s,%s)
                   ON CONFLICT(mail_domain_id) DO UPDATE SET
                     brevo_domain_id=COALESCE(NULLIF(EXCLUDED.brevo_domain_id,''),picho_brevo_sender_domains.brevo_domain_id),
                     provider_domain_name=EXCLUDED.provider_domain_name,
                     verified=EXCLUDED.verified,authenticated=EXCLUDED.authenticated,
                     registration_status='registered',
                     dns_publication_status=EXCLUDED.dns_publication_status,
                     dns_records=EXCLUDED.dns_records,updated_by=EXCLUDED.updated_by,
                     updated_at=NOW()
                   RETURNING id,brevo_domain_id,provider_domain_name,verified,authenticated,
                             registration_status,dns_publication_status,dns_records,created_at,updated_at""",
                (
                    str(uuid4()), str(context["tenant_id"]), str(context["mail_domain_id"]),
                    str(context["connection_id"]), provider_domain_id, provider_domain_name,
                    verified, authenticated, publication_status,
                    json.dumps({"provider": records, "publication": published_records}),
                    actor, actor,
                ),
            )
            saved = cur.fetchone()
            cur.execute(
                """INSERT INTO picho_brevo_sender_domain_events
                   (id,tenant_id,sender_domain_id,action,outcome,metadata,actor_identifier)
                   VALUES(%s,%s,%s,'registration_prepared',%s,%s::jsonb,%s)""",
                (
                    str(uuid4()), str(context["tenant_id"]), str(saved["id"]),
                    publication_status,
                    json.dumps({
                        "connection_type": context["connection_type"],
                        "record_count": len(records),
                        "published_count": sum(x.get("publication_status") in ("created", "reused_exact") for x in published_records),
                    }),
                    actor,
                ),
            )
    return {
        "id": str(saved["id"]),
        "domain": saved["provider_domain_name"],
        "brevo_domain_id": saved["brevo_domain_id"],
        "verified": saved["verified"],
        "authenticated": saved["authenticated"],
        "registration_status": saved["registration_status"],
        "dns_publication_status": saved["dns_publication_status"],
        "records": saved["dns_records"],
        "message": "DNS records are prepared additively. Brevo authentication is not triggered automatically.",
    }




def delete_brevo_sender_domain_and_owned_dns(domain_id: str, tenant_id: str) -> None:
    """Delete only mail-provider resources that are explicitly recorded as Picho-owned.

    An empty publication list means there is no Cloudflare operation to perform.
    A missing Brevo linkage means there is no Brevo operation to perform.
    """
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT m.domain_name,m.dns_publication_records,m.dkim_selector,m.spf_record,
                          d.provider_name,d.provider_zone_id,
                          b.provider_domain_name,b.dns_records
                   FROM picho_mail_domains m
                   LEFT JOIN picho_domain_connections d
                     ON d.tenant_id=m.tenant_id AND d.hostname=m.domain_name AND d.status='active'
                   LEFT JOIN picho_brevo_sender_domains b
                     ON b.tenant_id=m.tenant_id AND b.mail_domain_id=m.id
                   WHERE m.id=%s AND m.tenant_id=%s""", (domain_id,tenant_id))
            row=cur.fetchone()
    if not row:
        return

    # Inspect Brevo first. The persisted sender-domain association is the
    # authority for whether Picho owns a Brevo resource. A provider 404 is
    # already-clean; authentication and transient errors remain visible.
    provider_domain = row.get("provider_domain_name")
    if provider_domain:
        name = str(provider_domain).strip().rstrip(".").lower()
        try:
            _domain_config(name)
        except BrevoError as exc:
            if exc.status_code != 404:
                raise
        else:
            try:
                _brevo_request("DELETE", "/senders/domains/" + urllib.parse.quote(name, safe=""))
            except BrevoError as exc:
                if exc.status_code != 404:
                    raise

    # Mail DNS is domain-scoped. Remove the complete mail DNS set from this
    # exact assigned zone, not just record IDs that happened to be persisted
    # in the publication ledger. Website and unrelated customer records remain.
    zone_id = row.get("provider_zone_id")
    if row.get("provider_name") != "cloudflare" or not zone_id:
        raise RuntimeError("mail_delete_cloudflare_zone_unavailable")
    zone_id = str(zone_id)
    domain_name = str(row["domain_name"]).rstrip(".").lower()
    try:
        zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
    except cloudflare_dns.CloudflareError as exc:
        if not str(exc).startswith("cloudflare_api_error:404:"):
            raise
        zone = None  # The assigned zone is already absent.
    if zone is not None:
        if (str(zone.get("id") or "") != zone_id
                or str(zone.get("name") or "").rstrip(".").lower() != domain_name
                or zone.get("status") != "active"):
            raise RuntimeError("mail_delete_cloudflare_zone_identity_mismatch")

        saved_brevo = row.get("dns_records") if isinstance(row.get("dns_records"), dict) else {}
        provider_records = saved_brevo.get("provider") if isinstance(saved_brevo.get("provider"), list) else []
        records = cloudflare_dns.list_zone_records(zone_id)
        dkim_owner = (
            str(row.get("dkim_selector") or "").strip().rstrip(".").lower()
            + "._domainkey." + domain_name
        ) if row.get("dkim_selector") else ""
        dmarc_owner = "_dmarc." + domain_name
        brevo_owners = {
            (str(item.get("type") or "").upper(),
             str(item.get("name") or "").rstrip(".").lower())
            for item in provider_records if isinstance(item, dict)
        }
        brevo_txt_values = {
            (str(item.get("name") or "").rstrip(".").lower(),
             str(item.get("value") or "").strip().lower().rstrip("."))
            for item in provider_records
            if isinstance(item, dict) and str(item.get("type") or "").upper() == "TXT"
        }
        # Also include persisted publication entries for cases where Brevo's
        # current instructions have changed since the records were published.
        for item in saved_brevo.get("publication") or []:
            if isinstance(item, dict):
                item_type = str(item.get("type") or "").upper()
                item_name = str(item.get("name") or "").rstrip(".").lower()
                brevo_owners.add((item_type, item_name))
                if item_type == "TXT":
                    brevo_txt_values.add((
                        item_name, str(item.get("value") or "").strip().lower().rstrip(".")
                    ))

        def is_mail_dns_record(record: dict[str, Any]) -> bool:
            record_type = str(record.get("type") or "").upper()
            owner = str(record.get("name") or "").rstrip(".").lower()
            content = str(record.get("content") or "").strip().lower().rstrip(".")
            # MX at the domain apex is exclusively the mail-routing record.
            if record_type == "MX" and owner == domain_name:
                return True
            # Picho's SPF and DMARC records.
            if record_type == "TXT" and owner == domain_name and content.startswith("v=spf1"):
                return True
            if record_type == "TXT" and owner == dmarc_owner:
                return True
            # Picho DKIM plus every Brevo-provided DNS owner (TXT/CNAME).
            if dkim_owner and owner == dkim_owner and record_type in {"TXT", "CNAME"}:
                return True
            if record_type == "CNAME" and (record_type, owner) in brevo_owners:
                return True
            if record_type == "TXT" and (owner, content) in brevo_txt_values:
                return True
            # A legacy SPF value may differ in formatting; use the saved value
            # only at the apex and only when it is explicitly a mail SPF record.
            saved_spf = str(row.get("spf_record") or "").strip().lower()
            if record_type == "TXT" and owner == domain_name and saved_spf and content == saved_spf.rstrip("."):
                return True
            return False

        targets = [record for record in records if is_mail_dns_record(record)]
        for record in targets:
            record_id = str(record.get("id") or "")
            if record_id:
                cloudflare_dns.delete_zone_record(zone_id, record_id)

        # Confirm the entire mail DNS set is gone before allowing local deletion
        # to continue. The predicate is deliberately the same as the delete pass.
        remaining = cloudflare_dns.list_zone_records(zone_id)
        if any(is_mail_dns_record(record) for record in remaining):
            raise RuntimeError("mail_delete_cloudflare_records_not_confirmed")


def register_brevo_sender_domain(domain_id: UUID, tenant_id: str, actor: str) -> dict[str, Any]:
    context = _domain_context(domain_id, tenant_id)
    _require_ns_managed(context)
    # Registration is a preparation step only. Brevo DNS instructions are
    # returned to the customer for review; Cloudflare publication is a
    # separate, explicitly initiated lifecycle action.
    domain_name = context["domain_name"].strip().rstrip(".").lower()
    try:
        provider_response = _register_or_reuse(domain_name)
        records = normalize_brevo_dns_records(
            domain_name, provider_response.get("dns_records")
        )
        prepared_records = [
            {**record, "publication_status": "customer_action_required"}
            for record in records
        ]
        return _save_registration(
            context, provider_response, records, "instructions_required",
            prepared_records, actor
        )
    except BrevoError as exc:
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        if exc.status_code == 404:
            status = 502
        raise HTTPException(status, exc.code) from exc


def publish_brevo_sender_domain_dns(domain_id: UUID, tenant_id: str, actor: str) -> dict[str, Any]:
    """Publish the saved Brevo TXT/CNAME instructions additively to the assigned zone."""
    context = _domain_context(domain_id, tenant_id)
    _require_ns_managed(context)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT b.id,b.dns_records,m.domain_name,m.dkim_selector,
                          m.dkim_public_key,m.spf_record
                   FROM picho_brevo_sender_domains b
                   JOIN picho_mail_domains m ON m.id=b.mail_domain_id AND m.tenant_id=b.tenant_id
                   WHERE b.tenant_id=%s AND b.mail_domain_id=%s FOR UPDATE OF b""",
                (tenant_id, str(domain_id)),
            )
            saved = cur.fetchone()
            if saved is None:
                raise HTTPException(409, "brevo_sender_domain_not_registered")
            stored = saved.get("dns_records") if isinstance(saved.get("dns_records"), dict) else {}
            records = stored.get("provider") if isinstance(stored.get("provider"), list) else []
            if not records:
                raise HTTPException(409, "brevo_dns_records_not_available")

            status, publication = _prepare_dns_serialized(context, records)
            domain_name = str(saved["domain_name"]).rstrip(".").lower()
            mail_host = os.getenv("PICHO_MAIL_HOSTNAME", "").strip().rstrip(".").lower()
            if not mail_host or not saved.get("dkim_selector") or not saved.get("dkim_public_key"):
                raise HTTPException(409, "picho_mail_dns_baseline_not_ready")
            # One complete JSON plan represents the Picho baseline plus Brevo
            # records. Cloudflare's API applies records individually; baseline
            # records were already published by the preceding activation step.
            cloudflare_records = [
                {"type": "MX", "name": domain_name, "content": mail_host + ".", "priority": 10, "proxied": False},
                {"type": "TXT", "name": saved["dkim_selector"] + "._domainkey." + domain_name,
                 "content": "v=DKIM1; k=rsa; p=" + saved["dkim_public_key"], "proxied": False},
            ]
            cloudflare_records.extend(
                {"type": item["type"], "name": item["name"], "content": item["value"], "proxied": False}
                for item in records if item["name"] != "_dmarc." + domain_name
            )
            dmarc_publication = next(
                (item for item in publication if item.get("name") == "_dmarc." + domain_name),
                None,
            )
            if dmarc_publication and dmarc_publication.get("value"):
                cloudflare_records.append({
                    "type": "TXT", "name": dmarc_publication["name"],
                    "content": dmarc_publication["value"], "proxied": False,
                })
            cur.execute(
                """UPDATE picho_brevo_sender_domains
                   SET dns_publication_status=%s,
                       dns_records=jsonb_set(COALESCE(dns_records,'{}'::jsonb),
                           '{publication}',%s::jsonb,true),
                       updated_by=%s,updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s
                   RETURNING id,dns_publication_status,dns_records""",
                (status, json.dumps(publication), actor, str(saved["id"]), tenant_id),
            )
            updated = cur.fetchone()
            cur.execute(
                """INSERT INTO picho_brevo_sender_domain_events
                   (id,tenant_id,sender_domain_id,action,outcome,metadata,actor_identifier)
                   VALUES(%s,%s,%s,'dns_publication',%s,%s::jsonb,%s)""",
                (str(uuid4()), tenant_id, str(saved["id"]), status,
                 json.dumps({"record_count": len(records),
                             "created_count": sum(x.get("publication_status") == "created" for x in publication),
                             "conflict_count": sum(x.get("publication_status") == "conflict_requires_review" for x in publication)}),
                 actor),
            )
    authentication = None
    if updated["dns_publication_status"] == "prepared":
        authentication = trigger_brevo_sender_domain_authentication(domain_id, tenant_id, actor)
    return {
        "domain": context["domain_name"],
        "dns_publication_status": updated["dns_publication_status"],
        "authentication": authentication,
        "cloudflare_payload": {
            "domain": context["domain_name"],
            "zone_id": context["provider_zone_id"],
            "records": cloudflare_records,
        },
        "publication": publication,
        "message": "Brevo records were submitted additively. Existing or conflicting customer DNS records were not overwritten.",
    }


def _merge_provider_dns_status(saved_dns_records: Any, records: list[dict[str, str]]) -> dict[str, Any]:
    """Refresh Brevo's view while preserving the independent DNS publication history."""
    current = saved_dns_records if isinstance(saved_dns_records, dict) else {}
    return {**current, "provider": records}


def reconcile_brevo_sender_domain(domain_id: UUID, tenant_id: str, actor: str) -> dict[str, Any]:
    """Resume the Brevo lifecycle in order, retrying only incomplete stages.

    Brevo registration is GET-first and creates only after an authoritative 404.
    DNS publication uses the existing additive/conflict-aware Cloudflare path.
    Authentication is attempted only after live DNS verification.
    """
    context = _domain_context(domain_id, tenant_id)
    _require_ns_managed(context)
    domain_name = context["domain_name"].strip().rstrip(".").lower()

    # Stage 1: confirm or create the Brevo sender-domain association.
    try:
        provider_response = _register_or_reuse(domain_name)
    except BrevoError as exc:
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, "brevo_registration_failed:" + exc.code) from exc

    # Stage 2: fetch and validate the current provider DNS instructions.
    try:
        records = normalize_brevo_dns_records(domain_name, provider_response.get("dns_records"))
    except BrevoError as exc:
        raise HTTPException(502, "brevo_dns_instructions_failed:" + exc.code) from exc
    if not records:
        raise HTTPException(409, "brevo_dns_instructions_unavailable")

    # Persist the latest instructions without discarding the publication ledger.
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,dns_records FROM picho_brevo_sender_domains
                   WHERE tenant_id=%s AND mail_domain_id=%s FOR UPDATE""",
                (tenant_id, str(domain_id)),
            )
            saved = cur.fetchone()
            if saved is None:
                _save_registration(
                    context, provider_response, records, "instructions_required",
                    [{**record, "publication_status": "customer_action_required"} for record in records],
                    actor,
                )
            else:
                current = saved.get("dns_records") if isinstance(saved.get("dns_records"), dict) else {}
                merged = {**current, "provider": records}
                cur.execute(
                    """UPDATE picho_brevo_sender_domains
                       SET verified=%s,authenticated=%s,registration_status='registered',
                           provider_domain_name=%s,
                           brevo_domain_id=COALESCE(%s,brevo_domain_id),
                           dns_records=%s::jsonb,updated_by=%s,updated_at=NOW()
                       WHERE id=%s AND tenant_id=%s""",
                    (
                        provider_response.get("verified") is True,
                        provider_response.get("authenticated") is True,
                        str(provider_response.get("domain_name") or provider_response.get("domain") or domain_name).lower(),
                        str(provider_response["id"]) if provider_response.get("id") is not None else None,
                        json.dumps(merged), actor, str(saved["id"]), tenant_id,
                    ),
                )

    # Stage 3: reconcile Cloudflare. Existing exact records are reused;
    # missing records are created additively; conflicting customer records stop.
    try:
        publication = publish_brevo_sender_domain_dns(domain_id, tenant_id, actor)
    except HTTPException:
        raise
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(503, "cloudflare_dns_publication_failed:" + str(exc)) from exc

    publication_status = publication.get("dns_publication_status")
    if publication_status != "prepared":
        return {
            "domain": domain_name,
            "stage": "cloudflare_dns_publication",
            "lifecycle_status": "blocked",
            "registration_status": "registered",
            "dns_publication_status": publication_status,
            "publication": publication.get("publication", []),
            "authentication": publication.get("authentication"),
            "message": "Brevo registration and DNS instructions are ready, but Cloudflare publication requires review.",
        }

    # Stage 4: publish function verifies live DNS, requests authentication only
    # when needed, and performs a provider read-back before persisting the result.
    authentication = publication.get("authentication") or {}
    authenticated = authentication.get("authenticated") is True
    return {
        "domain": domain_name,
        "stage": "complete" if authenticated else "brevo_authentication",
        "lifecycle_status": "complete" if authenticated else "pending",
        "registration_status": "registered",
        "dns_publication_status": "prepared",
        "verified": authentication.get("verified") is True,
        "authenticated": authenticated,
        "authentication_status": authentication.get("authentication_status", "pending"),
        "missing_records": authentication.get("missing_records", []),
        "publication": publication.get("publication", []),
        "message": "Brevo authentication confirmed." if authenticated else "DNS is published and Brevo authentication is pending; retry Refresh to recheck and resume.",
    }


def refresh_brevo_sender_domain(domain_id: UUID, tenant_id: str, actor: str) -> dict[str, Any]:
    context = _domain_context(domain_id, tenant_id)
    _require_ns_managed(context)
    domain_name = context["domain_name"].strip().rstrip(".").lower()
    try:
        provider_response = _domain_config(domain_name)
        records = normalize_brevo_dns_records(domain_name, provider_response.get("dns_records"))
        # Status refresh is read-only at both providers. Do not republish records.
        with connect() as db:
            with db.cursor() as cur:
                cur.execute(
                    """UPDATE picho_brevo_sender_domains
                       SET verified=%s,authenticated=%s,
                           dns_records=jsonb_set(COALESCE(dns_records,'{}'::jsonb),'{provider}',%s::jsonb,true),
                           registration_status='registered',updated_by=%s,updated_at=NOW()
                       WHERE tenant_id=%s AND mail_domain_id=%s
                       RETURNING id,brevo_domain_id,provider_domain_name,verified,authenticated,
                                 registration_status,dns_publication_status,dns_records,created_at,updated_at""",
                    (
                        provider_response.get("verified") is True,
                        provider_response.get("authenticated") is True,
                        json.dumps(records), actor, tenant_id, str(domain_id),
                    ),
                )
                saved = cur.fetchone()
                if saved is None:
                    raise HTTPException(404, "brevo_sender_domain_not_registered")
                cur.execute(
                    """INSERT INTO picho_brevo_sender_domain_events
                       (id,tenant_id,sender_domain_id,action,outcome,metadata,actor_identifier)
                       VALUES(%s,%s,%s,'status_refreshed','succeeded',%s::jsonb,%s)""",
                    (
                        str(uuid4()), tenant_id, str(saved["id"]),
                        json.dumps({
                            "verified": provider_response.get("verified") is True,
                            "authenticated": provider_response.get("authenticated") is True,
                            "provider_record_count": len(records),
                        }),
                        actor,
                    ),
                )
        return {
            "id": str(saved["id"]),
            "domain": saved["provider_domain_name"],
            "brevo_domain_id": saved["brevo_domain_id"],
            "verified": saved["verified"],
            "authenticated": saved["authenticated"],
            "registration_status": saved["registration_status"],
            "dns_publication_status": saved["dns_publication_status"],
            "records": saved["dns_records"],
        }
    except BrevoError as exc:
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, exc.code) from exc


def _verify_live_brevo_dns(context: dict[str, Any], provider_records: list[dict[str, str]]) -> list[dict[str, str]]:
    """Verify Brevo's required records exist in the assigned Cloudflare zone.

    This is read-only. DMARC is excluded because Picho may safely merge its
    reporting policy, while Brevo authentication depends on its own DKIM and
    domain-verification records. Existing MX records are deliberately ignored.
    """
    domain_name = str(context["domain_name"]).strip().rstrip(".").lower()
    zone_id = str(context.get("provider_zone_id") or "")
    zone = cloudflare_dns._zone_request("GET", zone_id).get("result") or {}
    if (str(zone.get("id") or "") != zone_id
            or str(zone.get("name") or "").rstrip(".").lower() != domain_name
            or zone.get("status") != "active"):
        raise HTTPException(409, "cloudflare_zone_identity_mismatch")

    live_records = cloudflare_dns.list_zone_records(zone_id)
    missing: list[dict[str, str]] = []
    required = [item for item in provider_records
                if not (item.get("type") == "TXT" and item.get("name") == "_dmarc." + domain_name)]
    for expected in required:
        name = str(expected.get("name") or "").rstrip(".").lower()
        record_type = str(expected.get("type") or "").upper()
        value = str(expected.get("value") or "").strip()
        matches = [
            item for item in live_records
            if str(item.get("name") or "").rstrip(".").lower() == name
            and str(item.get("type") or "").upper() == record_type
        ]
        if not any(str(item.get("content") or "").strip().rstrip(".").lower()
                   == value.rstrip(".").lower() for item in matches):
            missing.append({"type": record_type, "name": name})
    return missing


def trigger_brevo_sender_domain_authentication(domain_id: UUID, tenant_id: str, actor: str) -> dict[str, Any]:
    """Check Brevo's current instructions and live Cloudflare DNS before acting.

    If all required DNS is present, persist status when Brevo is already
    authenticated; otherwise request authentication and re-read Brevo. Refresh
    never publishes, edits, or deletes DNS records.
    """
    context = _domain_context(domain_id, tenant_id)
    _require_ns_managed(context)
    domain_name = context["domain_name"].strip().rstrip(".").lower()

    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id,dns_records FROM picho_brevo_sender_domains
                   WHERE tenant_id=%s AND mail_domain_id=%s""",
                (tenant_id, str(domain_id)),
            )
            saved = cur.fetchone()
    if saved is None:
        raise HTTPException(409, "brevo_sender_domain_not_registered")

    try:
        # Fetch Brevo first so Cloudflare is checked against current provider
        # instructions, not a stale local copy.
        before = _domain_config(domain_name)
        provider_records = normalize_brevo_dns_records(
            domain_name, before.get("dns_records")
        )
    except BrevoError as exc:
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, exc.code) from exc

    if not provider_records:
        stored_dns = saved.get("dns_records") if isinstance(saved.get("dns_records"), dict) else {}
        stored_records = stored_dns.get("provider") if isinstance(stored_dns.get("provider"), list) else []
        provider_records = stored_records
    if not provider_records:
        raise HTTPException(409, "brevo_dns_records_not_available")

    # Always verify the current Brevo requirements against the assigned
    # Cloudflare zone, even if Brevo currently reports authenticated.
    try:
        missing = _verify_live_brevo_dns(context, provider_records)
    except cloudflare_dns.CloudflareError as exc:
        raise HTTPException(503, str(exc)) from exc
    if missing:
        return {
            "domain": domain_name,
            "verified": before.get("verified") is True,
            "authenticated": before.get("authenticated") is True,
            "authentication_status": "blocked_dns_records_missing",
            "missing_records": missing,
        }

    if before.get("authenticated") is True:
        after = before
        attempt_status = "already_authenticated"
    else:
        try:
            try:
                _brevo_request(
                    "PUT",
                    "/senders/domains/" + urllib.parse.quote(domain_name, safe="") + "/authenticate",
                )
            except BrevoError as exc:
                # Brevo can return 400 when an authentication request is
                # already pending. Re-read provider state before deciding.
                if exc.status_code != 400:
                    raise
            after = _domain_config(domain_name)
            attempt_status = "authenticated" if after.get("authenticated") is True else "pending"
            provider_records = normalize_brevo_dns_records(
                domain_name, after.get("dns_records")
            ) or provider_records
        except BrevoError as exc:
            status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
            raise HTTPException(status, exc.code) from exc

    verified = after.get("verified") is True
    authenticated = after.get("authenticated") is True
    current_dns = saved.get("dns_records") if isinstance(saved.get("dns_records"), dict) else {}
    merged_dns = {**current_dns, "provider": provider_records}
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE picho_brevo_sender_domains
                   SET verified=%s,authenticated=%s,dns_records=%s::jsonb,
                       updated_by=%s,updated_at=NOW()
                   WHERE id=%s AND tenant_id=%s""",
                (verified, authenticated, json.dumps(merged_dns), actor, str(saved["id"]), tenant_id),
            )
            cur.execute(
                """INSERT INTO picho_brevo_sender_domain_events
                   (id,tenant_id,sender_domain_id,action,outcome,metadata,actor_identifier)
                   VALUES(%s,%s,%s,'status_refreshed',%s,%s::jsonb,%s)""",
                (str(uuid4()), tenant_id, str(saved["id"]),
                 "succeeded" if authenticated else "prepared",
                 json.dumps({"verified": verified, "authenticated": authenticated,
                             "authentication_status": attempt_status,
                             "live_dns_verified": True,
                             "provider_record_count": len(provider_records)}), actor),
            )
    return {
        "domain": domain_name,
        "verified": verified,
        "authenticated": authenticated,
        "dns_publication_status": "prepared",
        "authentication_status": "authenticated" if authenticated else "pending",
        "missing_records": [],
    }


def _saved_brevo_status_rows(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Read persisted Brevo status without contacting Brevo or changing DNS."""
    with connect() as db:
        with db.cursor() as cur:
            query = """SELECT m.id AS domain_id,m.tenant_id,m.domain_name,
                              COALESCE(s.registration_status,'not_registered') AS registration_status,
                              s.verified,s.authenticated,
                              COALESCE(s.dns_publication_status,'not_started') AS dns_publication_status,
                              s.updated_at
                       FROM picho_mail_domains m
                       JOIN picho_domain_connections d
                         ON d.tenant_id=m.tenant_id AND d.hostname=m.domain_name
                       LEFT JOIN picho_brevo_sender_domains s
                         ON s.tenant_id=m.tenant_id AND s.mail_domain_id=m.id
                       WHERE d.connection_type='ns'"""
            params: tuple[Any, ...] = ()
            if tenant_id is not None:
                query += " AND m.tenant_id=%s"
                params = (tenant_id,)
            query += " ORDER BY m.domain_name"
            cur.execute(query, params)
            rows = cur.fetchall()
    return [{
        "domain_id": str(row["domain_id"]),
        "tenant_id": str(row["tenant_id"]),
        "domain_name": row["domain_name"],
        "registration_status": row["registration_status"],
        "verified": row["verified"],
        "authenticated": row["authenticated"],
        "dns_publication_status": row["dns_publication_status"],
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    } for row in rows]


@router.get("/api/v1/customer/mail/brevo-status")
def customer_brevo_status_inventory(who=Depends(customer)):
    return _saved_brevo_status_rows(str(who["tenant_id"]))


@router.get("/api/v1/admin/mail/brevo-status")
def operator_brevo_status_inventory(identity: dict = Depends(current_identity)):
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    return _saved_brevo_status_rows()


@router.post("/api/v1/customer/mail/domains/{domain_id}/brevo/register", status_code=201)
def customer_register_brevo_domain(domain_id: UUID, who=Depends(customer)):
    return register_brevo_sender_domain(domain_id, str(who["tenant_id"]), who["sub"])


@router.post("/api/v1/customer/mail/domains/{domain_id}/brevo/refresh")
def customer_refresh_brevo_domain(domain_id: UUID, who=Depends(customer)):
    """Resume incomplete Brevo registration, DNS publication, and authentication stages."""
    return reconcile_brevo_sender_domain(domain_id, str(who["tenant_id"]), who["sub"])


@router.post("/api/v1/customer/mail/domains/{domain_id}/brevo/publish")
def customer_publish_brevo_domain_dns(domain_id: UUID, who=Depends(customer)):
    return publish_brevo_sender_domain_dns(domain_id, str(who["tenant_id"]), who["sub"])


@router.get("/api/v1/customer/mail/domains/{domain_id}/brevo/raw")
def customer_brevo_raw_config(domain_id: UUID, who=Depends(customer)):
    """Return raw Brevo domain configuration for tenant-scoped diagnostics."""
    context = _domain_context(domain_id, str(who["tenant_id"]))
    _require_ns_managed(context)
    domain_name = context["domain_name"].strip().rstrip(".").lower()
    try:
        # Direct provider GET only: no normalization, persistence or DNS writes.
        return _domain_config(domain_name)
    except BrevoError as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "brevo_sender_domain_not_found") from exc
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, exc.code) from exc


@router.get("/api/v1/customer/mail/domains/{domain_id}/brevo/dns-instructions")
def customer_brevo_dns_instructions(domain_id: UUID, who=Depends(customer)):
    """Fetch current Brevo DNS instructions without registering or publishing DNS."""
    context = _domain_context(domain_id, str(who["tenant_id"]))
    _require_ns_managed(context)
    domain_name = context["domain_name"].strip().rstrip(".").lower()
    try:
        provider_response = _domain_config(domain_name)
        records = normalize_brevo_dns_records(domain_name, provider_response.get("dns_records"))
    except BrevoError as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "brevo_sender_domain_not_found") from exc
        status = 503 if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429 else 502
        raise HTTPException(status, exc.code) from exc
    return {
        "domain": domain_name,
        "verified": provider_response.get("verified") is True,
        "authenticated": provider_response.get("authenticated") is True,
        "records": records,
        "target": "Cloudflare",
        "read_only": True,
        "message": "Fetched from Brevo only. No Cloudflare DNS records were created, changed, or deleted.",
    }

@router.get("/api/v1/customer/mail/domains/{domain_id}/brevo")
def customer_brevo_status(domain_id: UUID, who=Depends(customer)):
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT id FROM picho_brevo_sender_domains
                   WHERE mail_domain_id=%s AND tenant_id=%s""",
                (str(domain_id), who["tenant_id"]),
            )
            exists = cur.fetchone()
    if not exists:
        raise HTTPException(404, "brevo_sender_domain_not_registered")
    return refresh_brevo_sender_domain(domain_id, str(who["tenant_id"]), who["sub"])


@router.get("/api/v1/admin/mail/domains/{domain_id}/brevo")
def operator_brevo_status(domain_id: UUID, identity: dict = Depends(current_identity)):
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT tenant_id FROM picho_mail_domains WHERE id=%s""",
                (str(domain_id),),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "mail_domain_not_found")
    return refresh_brevo_sender_domain(domain_id, str(row["tenant_id"]), identity["sub"])

@router.post("/api/v1/admin/mail/domains/{domain_id}/brevo/refresh")
def operator_refresh_brevo_domain(domain_id: UUID, identity: dict = Depends(current_identity)):
    """Run the same staged Brevo lifecycle reconciliation from the operator console."""
    if identity.get("role") != "operator":
        raise HTTPException(403, "operator_account_required")
    with connect() as db:
        with db.cursor() as cur:
            cur.execute(
                """SELECT tenant_id FROM picho_mail_domains WHERE id=%s""",
                (str(domain_id),),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "mail_domain_not_found")
    return reconcile_brevo_sender_domain(domain_id, str(row["tenant_id"]), identity["sub"])
