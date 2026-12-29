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
            {"success": True, "result": {"id": "ssl-setting", "value": "full"}},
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
        self.assertEqual(result["ssl_mode"], "full")
        self.assertEqual(result["ssl_mode_status"], "configured")
        self.assertTrue(result["created_new"])
        self.assertEqual(urlopen.call_count, 4)
        anchor_request = urlopen.call_args_list[0].args[0]
        lookup_request = urlopen.call_args_list[1].args[0]
        create_request = urlopen.call_args_list[2].args[0]
        ssl_request = urlopen.call_args_list[3].args[0]
        self.assertIn("/zones/picho-anchor-zone", anchor_request.full_url)
        self.assertIn("account.id=shared-account-id", lookup_request.full_url)
        create_payload = json.loads(create_request.data.decode("utf-8"))
        self.assertEqual(create_payload["account"]["id"], "shared-account-id")
        self.assertEqual(ssl_request.get_method(), "PATCH")
        self.assertIn("/zones/customer-zone-id/settings/ssl", ssl_request.full_url)
        self.assertEqual(json.loads(ssl_request.data.decode("utf-8")), {"value": "full"})

    @patch.dict("os.environ", {
        "PICHO_CLOUDFLARE_API_TOKEN": "test-token",
        "PICHO_CLOUDFLARE_ACCOUNT_ID": "shared-account-id",
    })
    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_existing_zone_ssl_mode_is_inspected_but_never_changed(self, urlopen):
        from unittest.mock import Mock
        import json

        payloads = [
            {"success": True, "result": [{
                "id": "existing-zone", "name": "customer.example", "status": "active",
                "name_servers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"],
            }]},
            {"success": True, "result": {"id": "ssl-setting", "value": "flexible"}},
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

        self.assertFalse(result["created_new"])
        self.assertEqual(result["ssl_mode"], "flexible")
        self.assertEqual(result["ssl_mode_status"], "requires_review")
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(urlopen.call_args_list[1].args[0].get_method(), "GET")
        self.assertIn("/settings/ssl", urlopen.call_args_list[1].args[0].full_url)

    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token"})
    @patch("app.cloudflare_dns.time.sleep")
    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_zone_request_retries_transient_transport_failure(self, urlopen, sleep):
        import json
        from unittest.mock import Mock
        good = Mock()
        good.__enter__ = Mock(return_value=good)
        good.__exit__ = Mock(return_value=False)
        good.read.return_value = json.dumps({"success": True, "result": {"status": "active"}}).encode()
        urlopen.side_effect = [__import__("urllib.error", fromlist=["URLError"]).URLError("temporary DNS failure"), good]

        result = cloudflare_dns._zone_request("GET", "customer-zone-id")

        self.assertEqual(result["result"]["status"], "active")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1)
        self.assertEqual(urlopen.call_args_list[0].kwargs["timeout"], 30)

    @patch.dict("os.environ", {"PICHO_CLOUDFLARE_API_TOKEN": "test-token"})
    @patch("app.cloudflare_dns.urllib.request.urlopen")
    def test_zone_request_does_not_retry_permission_failure(self, urlopen):
        import urllib.error
        error = urllib.error.HTTPError("https://api.cloudflare.com", 403, "forbidden", {}, None)
        urlopen.side_effect = error
        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "cloudflare_api_error:403"):
            cloudflare_dns._zone_request("GET", "customer-zone-id")
        urlopen.assert_called_once()


    @patch("app.cloudflare_dns._zone_request")
    @patch("app.cloudflare_dns.list_zone_records")
    def test_create_zone_record_allows_independent_txt_values(self, list_records, zone_request):
        list_records.return_value = [
            {"id": "verification", "type": "TXT", "content": "google-site-verification=abc"},
            {"id": "brevo", "type": "TXT", "content": "brevo-code=xyz"},
        ]
        zone_request.return_value = {"result": {"id": "spf-record", "type": "TXT",
            "name": "customer.example", "content": "v=spf1 include:example.net -all"}}

        result = cloudflare_dns.create_zone_record("zone-id", {
            "type": "TXT", "name": "customer.example",
            "content": "v=spf1 include:example.net -all",
        })

        self.assertTrue(result["created"])
        self.assertEqual(zone_request.call_args.args[0], "POST")

    @patch("app.cloudflare_dns.list_zone_records")
    def test_create_zone_record_rejects_second_spf_policy(self, list_records):
        list_records.return_value = [
            {"id": "spf-record", "type": "TXT", "content": "v=spf1 include:old.example -all"},
        ]

        with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "conflict"):
            cloudflare_dns.create_zone_record("zone-id", {
                "type": "TXT", "name": "customer.example",
                "content": "v=spf1 include:new.example -all",
            })

if __name__ == "__main__":
    unittest.main()
