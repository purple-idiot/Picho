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

    def test_zone_scoped_request_uses_provisioning_timeout(self):
        from unittest.mock import Mock
        import json

        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({"success": True, "result": {}}).encode()
        with patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token"}, clear=True), \
             patch("app.cloudflare_dns.urllib.request.urlopen", return_value=response) as urlopen:
            cloudflare_dns._zone_request("GET", "customer-zone-id")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 20)

    def test_transport_and_server_errors_are_retryable(self):
        for error in (
            "cloudflare_api_unavailable",
            "cloudflare_api_error:429",
            "cloudflare_api_error:500",
            "cloudflare_api_error:503",
        ):
            with self.subTest(error=error):
                self.assertTrue(cloudflare_dns.is_retryable_api_error(error))

    def test_client_errors_are_not_retryable(self):
        self.assertFalse(cloudflare_dns.is_retryable_api_error("cloudflare_api_error:403"))
        self.assertFalse(cloudflare_dns.is_retryable_api_error("cloudflare_api_rejected_request"))

    def test_missing_credentials_fail_closed(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "not_configured"):
                cloudflare_dns.zone_status()

    @patch.dict("os.environ", {
        "PICHO_CLOUDFLARE_API_TOKEN": "shared-account-token",
        "PICHO_CLOUDFLARE_ZONE_ID": "picho-anchor-zone",
    }, clear=True)
    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_create_zone_derives_shared_account_from_existing_picho_zone(self, urlopen):
        from unittest.mock import Mock
        import json

        payloads = [
            {"success": True, "result": {"id": "picho-anchor-zone", "account": {"id": "shared-account-id"}}},
            {"success": True, "result": []},
            {"success": True, "result": {"id": "customer-zone-id", "name": "customer.example",
                        "status": "pending", "name_servers": [
                            "ada.ns.cloudflare.com", "bob.ns.cloudflare.com"]}},
        ]
        responses = []
        for payload in payloads:
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.read.return_value = json.dumps(payload).encode("utf-8")
            responses.append(response)
        urlopen.side_effect = responses

        result = cloudflare_dns.create_zone("customer.example")

        self.assertEqual(result["zone_id"], "customer-zone-id")
        self.assertEqual(result["nameservers"], [
            "ada.ns.cloudflare.com", "bob.ns.cloudflare.com"
        ])
        self.assertEqual(urlopen.call_count, 3)
        anchor_request = urlopen.call_args_list[0].args[0]
        lookup_request = urlopen.call_args_list[1].args[0]
        create_request = urlopen.call_args_list[2].args[0]
        self.assertIn("/zones/picho-anchor-zone", anchor_request.full_url)
        self.assertIn("account.id=shared-account-id", lookup_request.full_url)
        create_payload = json.loads(create_request.data.decode("utf-8"))
        self.assertEqual(create_payload["account"]["id"], "shared-account-id")



    @patch("app.cloudflare_dns.list_zone_records", return_value=[
        {"id": "customer-a", "type": "A", "name": "example.test",
         "content": "192.0.2.20", "ttl": 300, "proxied": False}
    ])
    def test_matching_address_with_different_ttl_or_proxy_mode_is_not_reused(self, list_records):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict"):
            cloudflare_dns.create_zone_record("zone-1", {
                "type": "A", "name": "example.test", "content": "192.0.2.20",
                "ttl": 1, "proxied": True,
            })

    @patch("app.cloudflare_dns.list_zone_records", return_value=[
        {"id": "customer-cname", "type": "CNAME", "name": "example.test",
         "content": "customer-target.example."}
    ])
    def test_website_a_record_refuses_to_coexist_with_customer_cname(self, list_records):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict"):
            cloudflare_dns.create_zone_record("zone-1", {
                "type": "A", "name": "example.test", "content": "192.0.2.20",
                "ttl": 1, "proxied": True,
            })

    @patch("app.cloudflare_dns.list_zone_records", return_value=[
        {"id": "customer-a", "type": "A", "name": "www.example.test",
         "content": "192.0.2.30"}
    ])
    def test_website_cname_refuses_to_coexist_with_customer_a_record(self, list_records):
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict"):
            cloudflare_dns.create_zone_record("zone-1", {
                "type": "CNAME", "name": "www.example.test",
                "content": "hosting.example.test", "ttl": 1, "proxied": True,
            })

if __name__ == "__main__":
    unittest.main()
