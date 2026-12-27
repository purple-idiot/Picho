import os
import unittest
from unittest.mock import patch

from app import cloudflare_dns


class CloudflareZoneProvisioningTests(unittest.TestCase):
    def test_zone_provisioning_requires_account_scoped_configuration(self):
        with patch.dict(os.environ, {"PICHO_CLOUDFLARE_API_TOKEN": "", "PICHO_CLOUDFLARE_ACCOUNT_ID": ""}):
            with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "cloudflare_account_not_configured"):
                cloudflare_dns.create_zone("example.test")

    def test_zone_name_is_normalized_before_request_validation(self):
        with patch.dict(os.environ, {"PICHO_CLOUDFLARE_API_TOKEN": "test-token", "PICHO_CLOUDFLARE_ACCOUNT_ID": "test-account"}):
            with patch("app.cloudflare_dns.urllib.request.urlopen") as urlopen:
                response = unittest.mock.MagicMock()
                response.__enter__.return_value.read.return_value = (
                    b'{"success":true,"result":[{"id":"zone-1","name":"example.test","status":"pending","name_servers":["ns1.example.test","ns2.example.test"]}]}'
                )
                urlopen.return_value = response
                result = cloudflare_dns.create_zone("Example.Test.")
                self.assertEqual(result["zone_id"], "zone-1")
                self.assertEqual(result["nameservers"], ["ns1.example.test", "ns2.example.test"])
                request = urlopen.call_args.args[0]
                self.assertIn("name=example.test", request.full_url)


if __name__ == "__main__":
    unittest.main()
