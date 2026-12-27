import unittest

from app.dns_provider import DNSNameserverAssignment, DNSProvider, DNSRecord


class FakeDNSProvider:
    provider_name = "fake"

    def create_zone(self, hostname):
        return DNSNameserverAssignment("zone-1", ("ns1.example.test", "ns2.example.test"))

    def list_records(self, zone_id):
        return [DNSRecord("A", "www.example.test", "192.0.2.10", ttl=300)]

    def create_record(self, zone_id, record):
        return record

    def update_record(self, zone_id, record_id, record):
        return record

    def delete_record(self, zone_id, record_id):
        return None


class DNSProviderContractTests(unittest.TestCase):
    def test_provider_neutral_contract_is_structurally_implementable(self):
        provider: DNSProvider = FakeDNSProvider()
        assignment = provider.create_zone("example.test")
        self.assertEqual(assignment.zone_id, "zone-1")
        self.assertEqual(len(assignment.nameservers), 2)
        self.assertEqual(provider.list_records("zone-1")[0].record_type, "A")


if __name__ == "__main__":
    unittest.main()
