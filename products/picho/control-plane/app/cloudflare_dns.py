"""Cloudflare DNS integration for Picho-managed customer zones.

Default provisioning remains additive and conflict-safe. Customer record updates
and deletions are exposed only through the tenant-scoped manager, which resolves
the zone from an authenticated customer's domain connection before calling this
adapter with that explicit zone ID.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_BASE = "https://api.cloudflare.com/client/v4"
ALLOWED_TYPES = {"A", "AAAA", "CNAME", "TXT", "MX"}


class CloudflareError(RuntimeError):
    pass


def _config() -> tuple[str, str]:
    token = os.getenv("PICHO_CLOUDFLARE_API_TOKEN", "").strip()
    zone_id = os.getenv("PICHO_CLOUDFLARE_ZONE_ID", "").strip()
    if not token or not zone_id:
        raise CloudflareError("cloudflare_not_configured")
    return token, zone_id


def _request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token, _ = _config()
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API_BASE + path,
        data=body,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise CloudflareError("cloudflare_api_error:" + str(exc.code) + ":" + detail) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise CloudflareError("cloudflare_api_unavailable") from exc
    if not result.get("success"):
        raise CloudflareError("cloudflare_api_rejected_request")
    return result


def zone_status() -> dict[str, Any]:
    _, zone_id = _config()
    result = _request("GET", "/zones/" + urllib.parse.quote(zone_id, safe=""))
    zone = result.get("result") or {}
    return {
        "configured": True,
        "zone_id": zone.get("id"),
        "name": zone.get("name"),
        "status": zone.get("status"),
        "name_servers": zone.get("name_servers") or [],
        "paused": zone.get("paused"),
    }


def list_records(name: str | None = None) -> list[dict[str, Any]]:
    _, zone_id = _config()
    query = urllib.parse.urlencode({"per_page": 100, **({"name": name} if name else {})})
    result = _request("GET", "/zones/" + urllib.parse.quote(zone_id, safe="") + "/dns_records?" + query)
    return result.get("result") or []


def create_record(record: dict[str, Any]) -> dict[str, Any]:
    """Create an exact record idempotently; refuse to overwrite conflicts."""
    _, zone_id = _config()
    record_type = str(record.get("type", "")).upper()
    name = str(record.get("name", "")).strip().rstrip(".").lower()
    content = str(record.get("content", "")).strip()
    if record_type not in ALLOWED_TYPES or not name or not content:
        raise CloudflareError("invalid_dns_record")
    if record_type == "MX" and not isinstance(record.get("priority"), int):
        raise CloudflareError("mx_priority_required")
    if record_type != "MX" and "priority" in record:
        raise CloudflareError("priority_only_valid_for_mx")
    ttl = int(record.get("ttl", 1))
    if ttl != 1 and ttl < 60:
        raise CloudflareError("dns_ttl_invalid")
    proxied = bool(record.get("proxied", False))
    if proxied and record_type not in {"A", "AAAA", "CNAME"}:
        raise CloudflareError("record_type_cannot_be_proxied")
    if proxied and (name == "mail" or name.startswith(("mail.", "webmail."))):
        raise CloudflareError("mail_records_must_be_dns_only")
    existing = list_records(name)
    for item in existing:
        if item.get("type") == record_type and str(item.get("content", "")).strip() == content:
            if record_type != "MX" or item.get("priority") == record["priority"]:
                return {"created": False, "record": item}
        if item.get("type") == record_type:
            raise CloudflareError("dns_record_conflict_requires_manual_review")
    payload: dict[str, Any] = {
        "type": record_type,
        "name": name,
        "content": content,
        "ttl": int(record.get("ttl", 1)),
        "proxied": proxied,
    }
    if record_type == "MX":
        payload["priority"] = record["priority"]
    result = _request(
        "POST",
        "/zones/" + urllib.parse.quote(zone_id, safe="") + "/dns_records",
        payload,
    )
    return {"created": True, "record": result.get("result") or {}}


def create_zone(hostname: str) -> dict[str, Any]:
    """Create or resolve a dedicated Cloudflare zone for one customer domain.

    Requires an account-scoped token with Zone:Read and Zone:Edit permissions.
    Existing matching zones are returned rather than recreated.
    """
    token = os.getenv("PICHO_CLOUDFLARE_API_TOKEN", "").strip()
    account_id = os.getenv("PICHO_CLOUDFLARE_ACCOUNT_ID", "").strip()
    if not token:
        raise CloudflareError("cloudflare_account_not_configured")
    name = hostname.strip().rstrip(".").lower()
    if not name or len(name) > 253:
        raise CloudflareError("invalid_zone_name")

    def account_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            API_BASE + path, data=body, method=method,
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise CloudflareError("cloudflare_api_error:" + str(exc.code)) from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise CloudflareError("cloudflare_api_unavailable") from exc
        if not result.get("success"):
            raise CloudflareError("cloudflare_api_rejected_request")
        return result

    # Picho uses one operator-owned Cloudflare account. The account ID is
    # optional when a known Picho zone is already configured: resolve its
    # account from that zone instead of requiring a second manual setting.
    if not account_id:
        anchor_zone_id = os.getenv("PICHO_CLOUDFLARE_ZONE_ID", "").strip()
        if anchor_zone_id:
            anchor = account_request(
                "GET", "/zones/" + urllib.parse.quote(anchor_zone_id, safe="")
            ).get("result") or {}
            account_id = str((anchor.get("account") or {}).get("id") or "").strip()
        if not account_id:
            raise CloudflareError("cloudflare_account_not_configured")

    query = urllib.parse.urlencode({"name": name, "account.id": account_id, "per_page": 50})
    found = account_request("GET", "/zones?" + query).get("result") or []
    created_new = False
    if found:
        zone = next((item for item in found if str(item.get("name", "")).lower() == name), None)
        if zone is None:
            raise CloudflareError("cloudflare_zone_lookup_ambiguous")
    else:
        created = account_request("POST", "/zones", {
            "name": name, "account": {"id": account_id}, "type": "full",
        })
        zone = created.get("result") or {}
        created_new = True
    zone_id = zone.get("id")
    nameservers = zone.get("name_servers") or []
    if not zone_id or not isinstance(nameservers, list) or not nameservers:
        # Cloudflare can return an initially incomplete zone object. Read it once.
        refreshed = account_request("GET", "/zones/" + urllib.parse.quote(str(zone_id), safe=""))
        zone = refreshed.get("result") or zone
        zone_id = zone.get("id")
        nameservers = zone.get("name_servers") or []
    if not zone_id or not nameservers:
        raise CloudflareError("cloudflare_nameservers_not_available")

    # A newly created Picho zone must use encrypted origin connections. Full
    # supports Caddy's publicly trusted ACME certificate without weakening TLS
    # verification. Never rewrite the SSL mode of a pre-existing customer zone.
    ssl_mode = None
    ssl_mode_status = "unavailable"
    settings_path = "/zones/" + urllib.parse.quote(str(zone_id), safe="") + "/settings/ssl"
    try:
        if created_new:
            ssl_result = account_request("PATCH", settings_path, {"value": "full"})
        else:
            ssl_result = account_request("GET", settings_path)
        ssl_payload = ssl_result.get("result")
        # Cloudflare's zone setting endpoint returns an object. Treat any
        # malformed/provider-incompatible payload as unavailable rather than
        # allowing an attribute error to fail the entire provisioning request.
        ssl_mode = ssl_payload.get("value") if isinstance(ssl_payload, dict) else None
        ssl_mode_status = (
            "configured" if ssl_mode in {"full", "strict"} else
            "requires_review" if ssl_mode else
            ("configuration_required" if created_new else "inspection_unavailable")
        )
    except CloudflareError:
        # Keep the created zone persisted so a transient settings API failure
        # cannot orphan it; surface the TLS state for operator/customer follow-up.
        ssl_mode_status = "configuration_required" if created_new else "inspection_unavailable"

    return {"zone_id": zone_id, "name": zone.get("name"), "status": zone.get("status"),
            "nameservers": [str(item).lower() for item in nameservers],
            "ssl_mode": ssl_mode, "ssl_mode_status": ssl_mode_status,
            "created_new": created_new}


def _zone_request(method: str, zone_id: str, suffix: str = "", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = os.getenv("PICHO_CLOUDFLARE_API_TOKEN", "").strip()
    if not token or not zone_id.strip():
        raise CloudflareError("cloudflare_zone_not_configured")
    return _request_with_token(token, method, "/zones/" + urllib.parse.quote(zone_id, safe="") + suffix, payload)


def _request_with_token(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call Cloudflare with bounded retries for transient transport failures.

    Cloudflare zone activation is asynchronous, so a short network interruption
    must not permanently mark a correctly provisioned customer domain as failed.
    Authentication/permission and other HTTP responses are returned immediately.
    """
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API_BASE + path, data=body, method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json"},
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise CloudflareError("cloudflare_api_invalid_response")
            if not result.get("success"):
                errors = result.get("errors") or []
                codes = [str(item.get("code")) for item in errors if isinstance(item, dict) and item.get("code") is not None]
                suffix = ":" + ",".join(codes[:5]) if codes else ""
                raise CloudflareError("cloudflare_api_rejected_request" + suffix)
            return result
        except urllib.error.HTTPError as exc:
            # A 429 or 5xx may be transient, but do not hide a persistent
            # permission/configuration failure behind retries.
            if exc.code != 429 and not 500 <= exc.code <= 599:
                raise CloudflareError("cloudflare_api_error:" + str(exc.code)) from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        except CloudflareError:
            raise
        if attempt < 2:
            time.sleep(1 if attempt == 0 else 2)
    if isinstance(last_error, urllib.error.HTTPError):
        raise CloudflareError("cloudflare_api_error:" + str(last_error.code)) from last_error
    # Keep the stable error code: the activation worker explicitly retries it.
    raise CloudflareError("cloudflare_api_unavailable") from last_error


def zone_ssl_mode(zone_id: str) -> str:
    """Read, but never mutate, the SSL mode of an existing customer zone."""
    result = _zone_request("GET", zone_id, "/settings/ssl")
    value = str((result.get("result") or {}).get("value") or "").strip().lower()
    if not value:
        raise CloudflareError("cloudflare_ssl_mode_unavailable")
    return value


def list_zone_records(zone_id: str, name: str | None = None) -> list[dict[str, Any]]:
    """List all DNS records from an explicitly assigned customer zone."""
    records: list[dict[str, Any]] = []
    page = 1
    while True:
        params = {"per_page": 100, "page": page}
        if name:
            params["name"] = name
        result = _zone_request("GET", zone_id, "/dns_records?" + urllib.parse.urlencode(params))
        records.extend(result.get("result") or [])
        info = result.get("result_info") or {}
        if page >= int(info.get("total_pages", 1)):
            return records
        page += 1



def update_zone_txt_record(
    zone_id: str,
    record_id: str,
    *,
    expected_content: str,
    expected_name: str,
    content: str,
) -> dict[str, Any]:
    """CAS-style update of one TXT record, preserving its Cloudflare metadata.

    This narrow operation exists for PH-DOMAIN-10's reporting-address merge.
    It refuses stale, missing, duplicated or non-TXT targets and never changes
    a record whose content differs from the value inspected by the caller.
    """
    if not zone_id.strip() or not record_id.strip() or not content.strip():
        raise CloudflareError("dns_record_update_invalid")
    normalized_name = expected_name.strip().rstrip(".").lower()
    if not normalized_name.startswith("_dmarc.") or not normalized_name:
        raise CloudflareError("dmarc_record_name_invalid")
    records = list_zone_records(zone_id)
    at_owner = [
        item for item in records
        if str(item.get("name", "")).rstrip(".").lower() == normalized_name
    ]
    matches = [item for item in at_owner if item.get("id") == record_id]
    if len(at_owner) != 1 or len(matches) != 1:
        raise CloudflareError("dns_record_identity_conflict_requires_manual_review")
    existing = matches[0]
    if str(existing.get("type", "")).upper() != "TXT" or str(existing.get("name", "")).rstrip(".").lower() != normalized_name:
        raise CloudflareError("dns_record_type_conflict_requires_manual_review")
    if str(existing.get("content", "")) != expected_content:
        raise CloudflareError("dns_record_changed_requires_manual_review")
    payload: dict[str, Any] = {
        "type": "TXT",
        "name": existing["name"],
        "content": content,
        "ttl": existing.get("ttl", 1),
        "proxied": bool(existing.get("proxied", False)),
    }
    for key in ("comment", "tags", "settings"):
        if key in existing:
            payload[key] = existing[key]
    result = _zone_request(
        "PUT",
        zone_id,
        "/dns_records/" + urllib.parse.quote(record_id, safe=""),
        payload,
    )
    return result.get("result") or {}



def create_zone_record(zone_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Create or reuse an exact record in the specified zone; never update/delete."""
    record_type = str(record.get("type", "")).upper()
    name = str(record.get("name", "")).strip().rstrip(".").lower()
    content = str(record.get("content", "")).strip()
    if record_type not in {"A", "AAAA", "CNAME", "MX", "TXT", "SRV"} or not name:
        raise CloudflareError("invalid_dns_record")
    is_srv = record_type == "SRV"
    if is_srv:
        data = record.get("data")
        required = ("service", "proto", "name", "priority", "weight", "port", "target")
        if not isinstance(data, dict) or any(key not in data for key in required):
            raise CloudflareError("srv_data_required")
        if not all(isinstance(data[key], int) and 0 <= data[key] <= 65535 for key in ("priority", "weight", "port")):
            raise CloudflareError("srv_numeric_fields_invalid")
        content = ""
    elif not content:
        raise CloudflareError("dns_record_content_required")
    if record_type == "MX" and not isinstance(record.get("priority"), int):
        raise CloudflareError("mx_priority_required")
    if record_type != "MX" and "priority" in record:
        raise CloudflareError("priority_only_valid_for_mx")
    ttl = int(record.get("ttl", 1))
    if ttl != 1 and ttl < 60:
        raise CloudflareError("dns_ttl_invalid")
    proxied = bool(record.get("proxied", False))
    if proxied and record_type not in {"A", "AAAA", "CNAME"}:
        raise CloudflareError("record_type_cannot_be_proxied")
    if proxied and (name == "mail" or name.startswith(("mail.", "webmail."))):
        raise CloudflareError("mail_records_must_be_dns_only")
    existing = list_zone_records(zone_id, name)
    for item in existing:
        if item.get("type") != record_type:
            continue
        same = (item.get("data") == record.get("data")) if is_srv else str(item.get("content", "")).strip() == content
        if same and (record_type != "MX" or item.get("priority") == record["priority"]):
            return {"created": False, "record": item}
        if record_type == "TXT":
            # TXT owners legitimately hold multiple independent values
            # (for example site verification and Brevo authentication).
            # Refuse only a competing value for the same mail policy family.
            existing_content = str(item.get("content", "")).strip().lower()
            requested_content = content.lower()
            policy_prefixes = ("v=spf1", "v=dmarc1", "v=dkim1")
            existing_family = next((p for p in policy_prefixes if existing_content.startswith(p)), None)
            requested_family = next((p for p in policy_prefixes if requested_content.startswith(p)), None)
            if requested_family and existing_family == requested_family:
                raise CloudflareError("dns_record_conflict_requires_manual_review")
            continue
        raise CloudflareError("dns_record_conflict_requires_manual_review")
    payload: dict[str, Any] = {
        "type": record_type, "name": name, "ttl": ttl,
        "proxied": proxied,
    }
    if is_srv:
        payload["data"] = record["data"]
    else:
        payload["content"] = content
    if record_type == "MX":
        payload["priority"] = record["priority"]
    result = _zone_request("POST", zone_id, "/dns_records", payload)
    return {"created": True, "record": result.get("result") or {}}



def get_zone_record(zone_id: str, record_id: str) -> dict[str, Any]:
    """Read one record only from the explicitly assigned customer zone."""
    result = _zone_request(
        "GET", zone_id, "/dns_records/" + urllib.parse.quote(record_id, safe="")
    )
    record = result.get("result") or {}
    if str(record.get("id", "")) != record_id:
        raise CloudflareError("dns_record_not_found")
    return record


def _customer_record_payload(record: dict[str, Any]) -> dict[str, Any]:
    record_type = str(record.get("type", "")).upper()
    name = str(record.get("name", "")).strip().rstrip(".").lower()
    if record_type not in {"A", "AAAA", "CNAME", "MX", "TXT", "SRV"} or not name:
        raise CloudflareError("invalid_dns_record")
    ttl = int(record.get("ttl", 1))
    if ttl != 1 and not 60 <= ttl <= 86400:
        raise CloudflareError("dns_ttl_invalid")
    proxied = bool(record.get("proxied", False))
    if proxied and record_type not in {"A", "AAAA", "CNAME"}:
        raise CloudflareError("record_type_cannot_be_proxied")
    if proxied and name.startswith(("mail.", "webmail.")):
        raise CloudflareError("mail_records_must_be_dns_only")
    payload: dict[str, Any] = {
        "type": record_type, "name": name, "ttl": ttl, "proxied": proxied,
    }
    if record_type == "SRV":
        data = record.get("data")
        required = ("service", "proto", "name", "priority", "weight", "port", "target")
        if not isinstance(data, dict) or any(key not in data for key in required):
            raise CloudflareError("srv_data_required")
        payload["data"] = data
    else:
        content = str(record.get("content", "")).strip()
        if not content:
            raise CloudflareError("dns_record_content_required")
        payload["content"] = content
    if record_type == "MX":
        if not isinstance(record.get("priority"), int):
            raise CloudflareError("mx_priority_required")
        payload["priority"] = record["priority"]
    elif "priority" in record and record_type != "SRV":
        raise CloudflareError("priority_only_valid_for_mx")
    return payload


def update_zone_record(zone_id: str, record_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Replace one record in the specified zone; caller must verify tenant zone ownership."""
    payload = _customer_record_payload(record)
    result = _zone_request(
        "PUT", zone_id, "/dns_records/" + urllib.parse.quote(record_id, safe=""), payload
    )
    updated = result.get("result") or {}
    if str(updated.get("id", "")) != record_id:
        raise CloudflareError("dns_record_update_not_confirmed")
    return updated


def delete_zone_record(zone_id: str, record_id: str) -> dict[str, Any]:
    """Delete one record from the specified zone after tenant ownership was verified."""
    result = _zone_request(
        "DELETE", zone_id, "/dns_records/" + urllib.parse.quote(record_id, safe="")
    )
    deleted = result.get("result") or {}
    if str(deleted.get("id", "")) != record_id:
        raise CloudflareError("dns_record_delete_not_confirmed")
    return deleted


def delete_zone(zone_id: str, expected_hostname: str) -> dict[str, Any]:
    """Delete one exact customer zone after confirming its hostname and account.

    The configured anchor zone resolves the operator-owned Cloudflare account.
    This intentionally refuses deletion of the anchor zone or any other zone.
    """
    token = os.getenv("PICHO_CLOUDFLARE_API_TOKEN", "").strip()
    account_id = os.getenv("PICHO_CLOUDFLARE_ACCOUNT_ID", "").strip()
    anchor_zone_id = os.getenv("PICHO_CLOUDFLARE_ZONE_ID", "").strip()
    if not token or not zone_id.strip():
        raise CloudflareError("cloudflare_zone_not_configured")
    expected = expected_hostname.strip().rstrip(".").lower()
    if not expected:
        raise CloudflareError("invalid_zone_name")
    if anchor_zone_id and zone_id == anchor_zone_id:
        raise CloudflareError("refusing_to_delete_anchor_zone")

    # Resolve the account using the same configured anchor-zone mechanism as create_zone.
    def account_request(method: str, path: str) -> dict[str, Any]:
        request = urllib.request.Request(
            API_BASE + path, method=method,
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise CloudflareError("cloudflare_zone_not_found") from exc
            raise CloudflareError("cloudflare_api_error:" + str(exc.code)) from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise CloudflareError("cloudflare_api_unavailable") from exc
        if not result.get("success"):
            raise CloudflareError("cloudflare_api_rejected_request")
        return result

    if not account_id and anchor_zone_id:
        anchor = account_request(
            "GET", "/zones/" + urllib.parse.quote(anchor_zone_id, safe="")
        ).get("result") or {}
        account_id = str((anchor.get("account") or {}).get("id") or "").strip()
    if not account_id:
        raise CloudflareError("cloudflare_account_not_configured")

    zone = account_request(
        "GET", "/zones/" + urllib.parse.quote(zone_id, safe="")
    ).get("result") or {}
    if str(zone.get("id") or "") != zone_id:
        raise CloudflareError("cloudflare_zone_identity_mismatch")
    if str(zone.get("name") or "").lower() != expected:
        raise CloudflareError("cloudflare_zone_hostname_mismatch")
    if str((zone.get("account") or {}).get("id") or "") != account_id:
        raise CloudflareError("cloudflare_zone_account_mismatch")

    result = account_request(
        "DELETE", "/zones/" + urllib.parse.quote(zone_id, safe="")
    ).get("result") or {}
    if str(result.get("id") or "") != zone_id:
        raise CloudflareError("cloudflare_zone_delete_not_confirmed")
    return {"deleted": True, "zone_id": zone_id, "name": expected}

