import unittest
from unittest.mock import patch

from app import cloudflare_dns


class CloudflareDnsTests(unittest.TestCase):
    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token", "PICHO_CLOUDFLARE_ZONE_ID": "zone-test"})
    @patch("app.cloudflare_dns._request")
    def test_zone_status_returns_only_safe_zone_metadata(self, request):
        request.return_value = {"result": {"id": "zone-test", "name": "apsire.co.in",
            "status": "pending", "name_servers": ["ada.ns.cloudflare.com"], "paused": False}}
        result = cloudflare_dns.zone_status()
        self.assertEqual(result["name"], "apsire.co.in")
        self.assertNotIn("token", result)

    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token", "PICHO_CLOUDFLARE_ZONE_ID": "zone-test"})
    @patch("app.cloudflare_dns.list_records")
    @patch("app.cloudflare_dns._request")
    def test_exact_existing_record_is_idempotent(self, request, list_records):
        existing = {"id": "record-1", "type": "A", "content": "192.0.2.10"}
        list_records.return_value = [existing]
        result = cloudflare_dns.create_record({"type": "A", "name": "www.apsire.co.in", "content": "192.0.2.10"})
        self.assertFalse(result["created"])
        request.assert_not_called()

    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token", "PICHO_CLOUDFLARE_ZONE_ID": "zone-test"})
    @patch("app.cloudflare_dns.list_records", return_value=[{"type": "A", "content": "192.0.2.11"}])
    def test_conflicting_record_is_never_overwritten(self, list_records):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict"):
            cloudflare_dns.create_record({"type": "A", "name": "www.apsire.co.in", "content": "192.0.2.10"})

    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token", "PICHO_CLOUDFLARE_ZONE_ID": "zone-test"})
    def test_mail_records_cannot_be_proxied(self):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "dns_only"):
            cloudflare_dns.create_record({"type": "A", "name": "mail.apsire.co.in",
                "content": "192.0.2.10", "proxied": True})

    def test_missing_credentials_fail_closed(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "not_configured"):
                cloudflare_dns.zone_status()


if __name__ == "__main__":
    unittest.main()
