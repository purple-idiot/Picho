import json
import os
import unittest
from unittest.mock import MagicMock, patch

from app import cloudflare_dns


def response(payload):
    item = MagicMock()
    item.__enter__.return_value.read.return_value = json.dumps(payload).encode()
    return item


class PerDomainCloudflareRecordTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"PICHO_CLOUDFLARE_API_TOKEN": "test-token"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_create_uses_explicit_zone_id_and_creates_record(self, urlopen):
        urlopen.side_effect = [
            response({"success": True, "result": [], "result_info": {"total_pages": 1}}),
            response({"success": True, "result": {"id": "record-1", "type": "A", "name": "www.example.test", "content": "192.0.2.10", "ttl": 300, "proxied": False}}),
        ]
        result = cloudflare_dns.create_zone_record("customer-zone-7", {
            "type": "A", "name": "www.example.test", "content": "192.0.2.10", "ttl": 300,
        })
        self.assertTrue(result["created"])
        self.assertIn("/zones/customer-zone-7/dns_records?", urlopen.call_args_list[0].args[0].full_url)
        self.assertIn("/zones/customer-zone-7/dns_records", urlopen.call_args_list[1].args[0].full_url)

    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_exact_existing_record_is_reused(self, urlopen):
        existing = {"id": "record-existing", "type": "A", "name": "www.example.test", "content": "192.0.2.10"}
        urlopen.return_value = response({"success": True, "result": [existing], "result_info": {"total_pages": 1}})
        result = cloudflare_dns.create_zone_record("customer-zone-7", {
            "type": "A", "name": "www.example.test", "content": "192.0.2.10",
        })
        self.assertFalse(result["created"])
        urlopen.assert_called_once()

    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_conflicting_record_is_never_overwritten(self, urlopen):
        existing = {"id": "record-existing", "type": "A", "name": "www.example.test", "content": "192.0.2.11"}
        urlopen.return_value = response({"success": True, "result": [existing], "result_info": {"total_pages": 1}})
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict_requires_manual_review"):
            cloudflare_dns.create_zone_record("customer-zone-7", {
                "type": "A", "name": "www.example.test", "content": "192.0.2.10",
            })
        urlopen.assert_called_once()

    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_srv_uses_structured_cloudflare_data(self, urlopen):
        urlopen.side_effect = [
            response({"success": True, "result": [], "result_info": {"total_pages": 1}}),
            response({"success": True, "result": {"id": "srv-1", "type": "SRV", "name": "_sip._tcp.example.test", "data": {"service": "_sip", "proto": "_tcp", "name": "example.test", "priority": 10, "weight": 5, "port": 5060, "target": "sip.example.test"}}}),
        ]
        result = cloudflare_dns.create_zone_record("customer-zone-7", {
            "type": "SRV", "name": "_sip._tcp.example.test",
            "data": {"service": "_sip", "proto": "_tcp", "name": "example.test", "priority": 10, "weight": 5, "port": 5060, "target": "sip.example.test"},
        })
        self.assertTrue(result["created"])
        payload = json.loads(urlopen.call_args_list[1].args[0].data)
        self.assertIn("data", payload)
        self.assertNotIn("content", payload)

    def test_mail_host_cannot_be_proxied(self):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "mail_records_must_be_dns_only"):
            cloudflare_dns.create_zone_record("customer-zone-7", {
                "type": "A", "name": "mail.example.test", "content": "192.0.2.10", "proxied": True,
            })

    def test_invalid_ttl_is_rejected_before_provider_request(self):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "dns_ttl_invalid"):
            cloudflare_dns.create_zone_record("customer-zone-7", {
                "type": "A", "name": "www.example.test", "content": "192.0.2.10", "ttl": 30,
            })


    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_update_zone_txt_record_requires_matching_snapshot_and_preserves_metadata(self, urlopen):
        existing = {
            "id": "dmarc-1", "type": "TXT", "name": "_dmarc.example.test",
            "content": "v=DMARC1; p=reject", "ttl": 300, "proxied": False,
            "comment": "customer comment", "tags": ["customer-tag"],
        }
        urlopen.side_effect = [
            response({"success": True, "result": [existing], "result_info": {"total_pages": 1}}),
            response({"success": True, "result": {
                **existing, "content": "v=DMARC1; p=reject; rua=mailto:rua@dmarc.brevo.com"
            }}),
        ]
        result = cloudflare_dns.update_zone_txt_record(
            "customer-zone-7", "dmarc-1",
            expected_content="v=DMARC1; p=reject",
            expected_name="_dmarc.example.test",
            content="v=DMARC1; p=reject; rua=mailto:rua@dmarc.brevo.com",
        )
        self.assertIn("rua=mailto:rua@dmarc.brevo.com", result["content"])
        payload = json.loads(urlopen.call_args_list[1].args[0].data)
        self.assertEqual(payload["comment"], "customer comment")
        self.assertEqual(payload["tags"], ["customer-tag"])

    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_update_zone_txt_record_refuses_stale_content(self, urlopen):
        existing = {
            "id": "dmarc-1", "type": "TXT", "name": "_dmarc.example.test",
            "content": "v=DMARC1; p=reject",
        }
        urlopen.return_value = response({"success": True, "result": [existing], "result_info": {"total_pages": 1}})
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "changed_requires_manual_review"):
            cloudflare_dns.update_zone_txt_record(
                "customer-zone-7", "dmarc-1",
                expected_content="v=DMARC1; p=none",
                expected_name="_dmarc.example.test",
                content="v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com",
            )
        urlopen.assert_called_once()



if __name__ == "__main__":
    unittest.main()


class _DomainCursor:
    def __init__(self, connection_type="ns"):
        self.connection_type = connection_type
        self.statements = []
        self.fetchone_calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        self.fetchone_calls += 1
        return {
            "id": "00000000-0000-0000-0000-000000000001",
            "tenant_id": "tenant-1",
            "hostname": "example.test",
            "connection_type": self.connection_type,
            "status": "active",
            "provider_name": "cloudflare",
            "provider_zone_id": "zone-1",
        }


class _DomainConnection:
    def __init__(self, connection_type="ns"):
        self.cursor_instance = _DomainCursor(connection_type)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cursor_instance


class DomainDNSProvisioningTests(unittest.TestCase):
    def test_txt_domain_never_calls_cloudflare(self):
        from app import domain_dns
        from uuid import UUID
        from pydantic import TypeAdapter

        db = _DomainConnection("txt")
        record = domain_dns.DNSRecordInput(type="A", name="www.example.test", content="192.0.2.10")
        with patch.object(domain_dns, "connect", return_value=db):
            with patch.object(cloudflare_dns, "create_zone_record") as create:
                with self.assertRaisesRegex(ValueError, "requires_ns_connection"):
                    domain_dns.provision_default_records(UUID("00000000-0000-0000-0000-000000000001"), [record])
        create.assert_not_called()

    def test_default_records_wait_for_verified_nameserver_delegation(self):
        from app import domain_dns
        from uuid import UUID

        db = _DomainConnection("ns")
        db.cursor_instance.fetchone = lambda: {
            "id": "00000000-0000-0000-0000-000000000001",
            "tenant_id": "tenant-1",
            "hostname": "example.test",
            "connection_type": "ns",
            "status": "awaiting_nameserver_delegation",
            "provider_name": "cloudflare",
            "provider_zone_id": "zone-1",
        }
        record = domain_dns.DNSRecordInput(type="A", name="www.example.test", content="192.0.2.10")
        with patch.object(domain_dns, "connect", return_value=db), \
             patch.object(cloudflare_dns, "create_zone_record") as create:
            with self.assertRaisesRegex(ValueError, "nameserver_delegation_not_verified"):
                domain_dns.provision_default_records(UUID("00000000-0000-0000-0000-000000000001"), [record])
        create.assert_not_called()

    def test_record_outside_customer_zone_is_rejected(self):
        from app import domain_dns
        from uuid import UUID

        db = _DomainConnection("ns")
        record = domain_dns.DNSRecordInput(type="A", name="www.other.test", content="192.0.2.10")
        with patch.object(domain_dns, "connect", return_value=db):
            with patch.object(cloudflare_dns, "create_zone_record") as create:
                with self.assertRaisesRegex(ValueError, "outside_domain_zone"):
                    domain_dns.provision_default_records(UUID("00000000-0000-0000-0000-000000000001"), [record])
        create.assert_not_called()
