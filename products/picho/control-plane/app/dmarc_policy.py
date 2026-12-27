"""Safe standard DMARC policy preparation for PH-DOMAIN-10.

Only the reporting destination is merged into an existing valid policy. Existing
policy and extension tags are preserved; malformed or ambiguous RRsets fail
closed for operator review.
"""
from __future__ import annotations

from typing import Any

import dns.exception
import dns.resolver

from app import cloudflare_dns

DEFAULT_DMARC_POLICY = "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com"
DEFAULT_REPORTING_URI = "mailto:rua@dmarc.brevo.com"


class DmarcPolicyError(RuntimeError):
    """A DMARC record cannot safely be prepared without operator review."""


def _parse_record(value: str) -> tuple[list[tuple[str, str]], dict[str, str]]:
    if not isinstance(value, str) or not value.strip():
        raise DmarcPolicyError("dmarc_record_malformed")
    parts = [part.strip() for part in value.split(";") if part.strip()]
    tags: list[tuple[str, str]] = []
    indexed: dict[str, str] = {}
    for part in parts:
        if "=" not in part:
            raise DmarcPolicyError("dmarc_record_malformed")
        key, raw_value = part.split("=", 1)
        key, raw_value = key.strip(), raw_value.strip()
        normalized_key = key.lower()
        if not key or not raw_value or normalized_key in indexed:
            raise DmarcPolicyError("dmarc_record_malformed")
        if not normalized_key.replace("_", "").isalnum():
            raise DmarcPolicyError("dmarc_record_malformed")
        tags.append((key, raw_value))
        indexed[normalized_key] = raw_value
    if not tags or tags[0][0].lower() != "v" or indexed.get("v", "").lower() != "dmarc1":
        raise DmarcPolicyError("dmarc_record_malformed")
    if indexed.get("p", "").lower() not in {"none", "quarantine", "reject"}:
        raise DmarcPolicyError("dmarc_record_malformed")
    return tags, indexed


def _reporting_uris(value: str | None) -> list[str]:
    if value is None:
        return []
    _, tags = _parse_record(value)
    raw = tags.get("rua", "")
    if not raw:
        return []
    uris = [item.strip() for item in raw.split(",")]
    if any(not item or ":" not in item for item in uris):
        raise DmarcPolicyError("dmarc_reporting_address_malformed")
    return uris


def _required_reporting_uris(provider_value: str | None) -> list[str]:
    # Brevo-provided reporting destinations are honoured verbatim. The
    # standard Picho/Brevo aggregate destination is always included as well.
    supplied = _reporting_uris(provider_value)
    result: list[str] = []
    seen: set[str] = set()
    for uri in [*supplied, DEFAULT_REPORTING_URI]:
        key = uri.casefold()
        if key not in seen:
            seen.add(key)
            result.append(uri)
    return result


def merge_reporting_addresses(existing_value: str, required_uris: list[str]) -> str:
    """Add missing rua destinations while preserving every existing DMARC tag."""
    tags, indexed = _parse_record(existing_value)
    current = _reporting_uris(existing_value)
    seen = {item.casefold() for item in current}
    additions = [item for item in required_uris if item.casefold() not in seen]
    if not additions:
        return existing_value
    merged = [*current, *additions]
    output: list[str] = []
    rua_written = False
    for key, value in tags:
        if key.lower() == "rua":
            output.append(f"{key}={','.join(merged)}")
            rua_written = True
        else:
            output.append(f"{key}={value}")
    if not rua_written:
        output.append(f"rua={','.join(merged)}")
    return "; ".join(output)



def _new_policy_value(required_uris: list[str]) -> str:
    if required_uris == [DEFAULT_REPORTING_URI]:
        return DEFAULT_DMARC_POLICY
    return "v=DMARC1; p=none; rua=" + ",".join(required_uris)


def inspect_external_dmarc(
    domain_name: str,
    provider_value: str | None = None,
) -> dict[str, str]:
    """Read public external DNS and return customer instructions without writing."""
    owner = "_dmarc." + domain_name.strip().rstrip(".").lower()
    resolver = dns.resolver.Resolver()
    resolver.timeout = 2.0
    resolver.lifetime = 5.0
    try:
        answers = resolver.resolve(owner, "TXT")
        values = [b"".join(item.strings).decode("utf-8", "replace") for item in answers]
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        values = []
    except (dns.exception.DNSException, OSError, ValueError) as exc:
        raise DmarcPolicyError("dmarc_dns_lookup_unavailable_requires_review") from exc

    required_uris = _required_reporting_uris(provider_value)
    if not values:
        return {
            "publication_status": "customer_action_required",
            "record_name": owner,
            "record_value": _new_policy_value(required_uris),
        }
    if len(values) != 1:
        raise DmarcPolicyError("dmarc_multiple_or_conflicting_records_requires_review")
    merged = merge_reporting_addresses(values[0], required_uris)
    return {
        "publication_status": "already_configured" if merged == values[0] else "customer_action_required",
        "record_name": owner,
        "record_value": merged,
    }


def ensure_standard_dmarc(
    zone_id: str,
    domain_name: str,
    provider_value: str | None = None,
) -> dict[str, Any]:
    """Create, reuse, or safely merge one DMARC TXT record in an assigned zone."""
    domain = domain_name.strip().rstrip(".").lower()
    if not domain or any(not label for label in domain.split(".")):
        raise DmarcPolicyError("dmarc_domain_invalid")
    owner = "_dmarc." + domain
    required_uris = _required_reporting_uris(provider_value)
    records = cloudflare_dns.list_zone_records(zone_id, owner)
    at_owner = [item for item in records if str(item.get("name", "")).rstrip(".").lower() == owner]
    txt_records = [item for item in at_owner if str(item.get("type", "")).upper() == "TXT"]
    if len(at_owner) > 1 or len(txt_records) > 1:
        raise DmarcPolicyError("dmarc_multiple_or_conflicting_records_requires_review")
    if at_owner and not txt_records:
        raise DmarcPolicyError("dmarc_non_txt_record_conflict_requires_review")
    if not txt_records:
        try:
            outcome = cloudflare_dns.create_zone_record(zone_id, {
                "type": "TXT",
                "name": owner,
                "content": _new_policy_value(required_uris),
                "ttl": 1,
                "proxied": False,
            })
        except cloudflare_dns.CloudflareError:
            # A concurrent writer may have created the owner after the read.
            # Re-read and classify; never retry a blind create.
            latest = cloudflare_dns.list_zone_records(zone_id, owner)
            if latest:
                raise DmarcPolicyError("dmarc_concurrent_record_requires_review")
            raise
        record = outcome.get("record") or {}
        return {
            "publication_status": "reused_exact" if not outcome.get("created") else "created",
            "record_name": owner,
            "record_value": record.get("content") or _new_policy_value(required_uris),
            "provider_record_id": record.get("id"),
        }

    existing = txt_records[0]
    existing_value = existing.get("content")
    if not isinstance(existing_value, str):
        raise DmarcPolicyError("dmarc_record_malformed")
    merged_value = merge_reporting_addresses(existing_value, required_uris)
    if merged_value == existing_value:
        return {
            "publication_status": "reused_exact",
            "record_name": owner,
            "record_value": existing_value,
            "provider_record_id": existing.get("id"),
        }
    record_id = existing.get("id")
    if not isinstance(record_id, str) or not record_id:
        raise DmarcPolicyError("dmarc_record_identity_missing_requires_review")
    updated = cloudflare_dns.update_zone_txt_record(
        zone_id, record_id, expected_content=existing_value,
        expected_name=owner, content=merged_value
    )
    return {
        "publication_status": "updated_reporting",
        "record_name": owner,
        "record_value": updated.get("content") or merged_value,
        "provider_record_id": record_id,
    }
