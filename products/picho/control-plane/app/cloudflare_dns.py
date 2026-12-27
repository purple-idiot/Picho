"""Cloudflare DNS integration for operator-managed Picho zones.

This adapter is deliberately additive: it can inspect and create records, but it
never edits or deletes existing DNS records. Conflicts require operator review.
"""
from __future__ import annotations

import json
import os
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
    if not token or not account_id:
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

    query = urllib.parse.urlencode({"name": name, "account.id": account_id, "per_page": 50})
    found = account_request("GET", "/zones?" + query).get("result") or []
    if found:
        zone = next((item for item in found if str(item.get("name", "")).lower() == name), None)
        if zone is None:
            raise CloudflareError("cloudflare_zone_lookup_ambiguous")
    else:
        created = account_request("POST", "/zones", {
            "name": name, "account": {"id": account_id}, "type": "full",
        })
        zone = created.get("result") or {}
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
    return {"zone_id": zone_id, "name": zone.get("name"), "status": zone.get("status"),
            "nameservers": [str(item).lower() for item in nameservers]}
