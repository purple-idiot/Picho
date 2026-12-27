"""Provider-neutral DNS lifecycle contract (PH-DOMAIN-01).

Concrete Cloudflare and external-DNS implementations are delivered by later
milestones. This interface keeps onboarding orchestration independent of any
one provider and deliberately contains no credentials or network client.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class DNSNameserverAssignment:
    zone_id: str
    nameservers: tuple[str, ...]


@dataclass(frozen=True)
class DNSRecord:
    record_type: str
    name: str
    content: str
    ttl: int | None = None
    proxied: bool | None = None
    priority: int | None = None


class DNSProvider(Protocol):
    """Contract for provider-backed DNS operations used by later milestones."""

    provider_name: str

    def create_zone(self, hostname: str) -> DNSNameserverAssignment:
        """Create or resolve the provider zone and return its delegation data."""
        ...

    def list_records(self, zone_id: str) -> Sequence[DNSRecord]:
        """Return records currently present in a provider zone."""
        ...

    def create_record(self, zone_id: str, record: DNSRecord) -> DNSRecord:
        """Create one record or raise a provider-specific conflict/error."""
        ...

    def update_record(self, zone_id: str, record_id: str, record: DNSRecord) -> DNSRecord:
        """Update one explicitly identified record."""
        ...

    def delete_record(self, zone_id: str, record_id: str) -> None:
        """Delete one explicitly identified record."""
        ...
