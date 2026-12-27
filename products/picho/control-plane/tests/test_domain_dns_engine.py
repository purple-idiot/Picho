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


if __name__ == "__main__":
    unittest.main()
