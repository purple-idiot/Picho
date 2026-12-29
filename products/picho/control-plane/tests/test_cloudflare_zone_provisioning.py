import os
import unittest
from unittest.mock import patch

from app import cloudflare_dns


class CloudflareZoneProvisioningTests(unittest.TestCase):
    def test_zone_provisioning_requires_account_scoped_configuration(self):
        with patch.dict(os.environ, {"PICHO_CLOUDFLARE_API_TOKEN": "", "PICHO_CLOUDFLARE_ACCOUNT_ID": ""}):
            with self.assertRaisesRegex(cloudflare_dns.CloudflareError, "cloudflare_account_not_configured"):
                cloudflare_dns.create_zone("example.test")

    def test_provider_http_error_does_not_expose_cloudflare_token_or_body(self):
        import urllib.error
        secret = "cloudflare-secret-test-value"
        body = ("provider diagnostic " + secret).encode()
        error = urllib.error.HTTPError(
            "https://api.cloudflare.com/client/v4/zones", 401, "unauthorized",
            {}, __import__("io").BytesIO(body),
        )
        with patch.dict(os.environ, {
            "PICHO_CLOUDFLARE_API_TOKEN": secret,
            "PICHO_CLOUDFLARE_ACCOUNT_ID": "test-account",
        }), patch("app.cloudflare_dns.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(cloudflare_dns.CloudflareError) as caught:
                cloudflare_dns.create_zone("example.test")
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("provider diagnostic", str(caught.exception))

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
                self.assertIsNone(result["ssl_mode"])
                self.assertEqual(result["ssl_mode_status"], "inspection_unavailable")
                request = urlopen.call_args_list[0].args[0]
                self.assertIn("name=example.test", request.full_url)


if __name__ == "__main__":
    unittest.main()


class _ProvisioningCursor:
    def __init__(self):
        self.statements = []
        self.fetchone_calls = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        self.fetchone_calls += 1
        if self.fetchone_calls == 1:
            return {
                "id": "00000000-0000-0000-0000-000000000001",
                "hostname": "example.test",
                "connection_type": "ns",
                "status": "pending_zone_provisioning",
                "provider_zone_id": None,
            }
        return None


class _ProvisioningConnection:
    def __init__(self):
        self.cursor_instance = _ProvisioningCursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.committed = exc_type is None
        return False

    def cursor(self):
        return self.cursor_instance


class DomainProvisioningFailurePersistenceTests(unittest.TestCase):
    def test_cloudflare_failure_is_returned_after_transaction_commits(self):
        from uuid import UUID
        from app import domain_connections

        connection = _ProvisioningConnection()
        with patch.object(domain_connections, "_connect", return_value=connection):
            with patch.object(
                domain_connections.cloudflare_dns,
                "create_zone",
                side_effect=cloudflare_dns.CloudflareError("cloudflare_api_unavailable"),
            ):
                result = domain_connections.provision_ns_domain_connection(
                    UUID("00000000-0000-0000-0000-000000000001")
                )

        self.assertTrue(connection.committed)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["_http_error"], "domain_setup_temporarily_unavailable")
        self.assertTrue(any("status='failed'" in query for query, _ in connection.cursor_instance.statements))
    
    def test_failed_zone_provisioning_can_be_retried_without_duplicate_state(self):
        from uuid import UUID
        from app import domain_connections

        connection_id = UUID("00000000-0000-0000-0000-000000000001")

        class RetryCursor:
            def __init__(self, provisioned=False):
                self.provisioned = provisioned
                self.statements = []
                self.fetches = 0

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, query, params=None):
                self.statements.append((query, params))

            def fetchone(self):
                self.fetches += 1
                if self.fetches == 1:
                    return {
                        "id": str(connection_id), "hostname": "example.test",
                        "connection_type": "ns", "status": "failed",
                        "provider_zone_id": "zone-recovered" if self.provisioned else None,
                    }
                return {
                    "id": str(connection_id), "hostname": "example.test",
                    "connection_type": "ns", "status": "awaiting_nameserver_delegation",
                    "provider_name": "cloudflare", "provider_zone_id": "zone-recovered",
                    "nameservers": ["ada.ns.cloudflare.com"],
                    "provisioned_at": None, "provisioning_attempts": 2,
                }

        class RetryConnection:
            def __init__(self, provisioned=False):
                self.cursor_instance = RetryCursor(provisioned)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def cursor(self):
                return self.cursor_instance

        first = RetryConnection()
        second = RetryConnection()
        with patch.object(domain_connections, "_connect", side_effect=[first, second]), \
             patch.object(
                 domain_connections.cloudflare_dns, "create_zone",
                 side_effect=[
                     cloudflare_dns.CloudflareError("cloudflare_api_unavailable"),
                     {"zone_id": "zone-recovered", "nameservers": ["ada.ns.cloudflare.com"]},
                 ],
             ) as create_zone:
            failed = domain_connections.provision_ns_domain_connection(connection_id)
            recovered = domain_connections.provision_ns_domain_connection(connection_id)

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(recovered["provider_zone_id"], "zone-recovered")
        self.assertEqual(recovered["status"], "awaiting_nameserver_delegation")
        self.assertEqual(create_zone.call_count, 2)
        for connection in (first, second):
            self.assertTrue(any("FOR UPDATE" in query for query, _ in connection.cursor_instance.statements))
        self.assertTrue(any("provisioning_attempts=provisioning_attempts+1" in query
                            for query, _ in first.cursor_instance.statements))

    def test_repeated_provision_request_reuses_persisted_zone_without_provider_write(self):
        from uuid import UUID
        from app import domain_connections

        class ExistingCursor:
            def __init__(self):
                self.statements = []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params=None): self.statements.append((query, params))
            def fetchone(self):
                return {
                    "id": "00000000-0000-0000-0000-000000000001",
                    "hostname": "example.test", "connection_type": "ns",
                    "status": "awaiting_nameserver_delegation",
                    "provider_name": "cloudflare", "provider_zone_id": "zone-existing",
                    "nameservers": ["ada.ns.cloudflare.com"], "provisioned_at": None,
                    "provisioning_attempts": 1,
                }

        class ExistingConnection:
            def __init__(self): self.cursor_value = ExistingCursor()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        connection = ExistingConnection()
        with patch.object(domain_connections, "_connect", return_value=connection), \
             patch.object(domain_connections.cloudflare_dns, "create_zone") as create_zone:
            result = domain_connections.provision_ns_domain_connection(
                UUID("00000000-0000-0000-0000-000000000001")
            )

        self.assertEqual(result["provider_zone_id"], "zone-existing")
        self.assertEqual(result["status"], "awaiting_nameserver_delegation")
        self.assertEqual(len(connection.cursor_value.statements), 2)
        self.assertIn("FOR UPDATE", connection.cursor_value.statements[0][0])
        create_zone.assert_not_called()
