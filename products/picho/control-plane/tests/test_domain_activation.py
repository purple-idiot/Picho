import unittest

from app.domain_activation import evaluate_activation


class DomainActivationTests(unittest.TestCase):
    def test_pending_when_cloudflare_zone_is_not_active(self):
        self.assertEqual(
            evaluate_activation("pending", ["ns1.example.test"], [], False),
            ("awaiting_nameserver_delegation", "cloudflare_zone_not_active"),
        )

    def test_pending_when_public_delegation_does_not_match(self):
        self.assertEqual(
            evaluate_activation("active", ["ns1.example.test", "ns2.example.test"],
                                ["ns1.example.test"], False),
            ("awaiting_nameserver_delegation", "nameserver_delegation_pending"),
        )

    def test_pending_when_authoritative_response_is_missing(self):
        self.assertEqual(
            evaluate_activation("active", ["ns1.example.test"], ["ns1.example.test"], False),
            ("awaiting_nameserver_delegation", "authoritative_dns_response_pending"),
        )

    def test_active_only_after_all_checks_pass(self):
        self.assertEqual(
            evaluate_activation("active", ["NS1.Example.Test."],
                                ["ns1.example.test"], True),
            ("active", None),
        )

    def test_transient_cloudflare_api_failure_remains_retryable(self):
        from app.cloudflare_dns import is_retryable_api_error

        self.assertTrue(is_retryable_api_error("cloudflare_api_unavailable"))
        self.assertTrue(is_retryable_api_error("cloudflare_api_error:503"))
        self.assertFalse(is_retryable_api_error("cloudflare_api_error:403"))

    def test_failed_when_cloudflare_zone_is_deleted_or_moved(self):
        for provider_status in ("deleted", "moved"):
            self.assertEqual(
                evaluate_activation(provider_status, ["ns1.example.test"],
                                    ["ns1.example.test"], True),
                ("failed", "cloudflare_zone_" + provider_status),
            )


if __name__ == "__main__":
    unittest.main()

class CustomerNameserverVerificationApiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.auth import issue_access_token
        from app.main import app
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = "b2c2a1e1-9e61-4c33-88df-8c1e8f3e7e91"
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    def test_customer_can_verify_only_its_nameserver_delegation(self):
        from unittest.mock import patch
        from uuid import uuid4
        connection_id = uuid4()
        expected = {
            "id": str(connection_id), "hostname": "example.test",
            "status": "active", "assigned_nameservers": ["ns1.example.test", "ns2.example.test"],
            "observed_nameservers": ["ns1.example.test", "ns2.example.test"],
            "authoritative_soa": True, "activation_error": None,
        }
        with patch("app.domain_activation.check_domain_activation", return_value=expected) as check:
            response = self.client.post(
                f"/api/v1/customer/domain-connections/{connection_id}/verify-nameservers",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "active")
        check.assert_called_once_with(connection_id, self.tenant_id)

    def test_customer_nameserver_verification_requires_customer_identity(self):
        from uuid import uuid4
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{uuid4()}/verify-nameservers"
        )
        self.assertEqual(response.status_code, 401)





class WebsiteDnsDefaultsTests(unittest.TestCase):
    def test_builds_apex_and_www_records_from_configured_public_addresses(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app import domain_dns

        connection_id = uuid4()
        cursor = MagicMock()
        cursor.fetchone.return_value = {"hostname": "example.test"}
        db = MagicMock()
        db.__enter__.return_value = db
        db.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_dns.connect", return_value=db), \
             patch.dict("os.environ", {
                 "PICHO_PUBLIC_IPV4": "192.0.2.20",
                 "PICHO_PUBLIC_IPV6": "2001:db8::20",
             }, clear=True), \
             patch("app.domain_dns.provision_default_records", return_value={
                 "records": [{"created": True}, {"created": True},
                             {"created": True}, {"created": True}],
                 "message": "provisioned",
             }) as provision:
            result = domain_dns.provision_website_defaults(connection_id)

        self.assertEqual(result["status"], "created")
        records = provision.call_args.args[1]
        self.assertEqual(
            [(item.type, item.name, item.content) for item in records],
            [
                ("A", "example.test", "192.0.2.20"),
                ("A", "www.example.test", "192.0.2.20"),
                ("AAAA", "example.test", "2001:db8::20"),
                ("AAAA", "www.example.test", "2001:db8::20"),
            ],
        )
        self.assertTrue(all(item.proxied for item in records))

    def test_missing_public_ipv4_does_not_write_dns(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app import domain_dns

        cursor = MagicMock()
        cursor.fetchone.return_value = {"hostname": "example.test"}
        db = MagicMock()
        db.__enter__.return_value = db
        db.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_dns.connect", return_value=db), \
             patch.dict("os.environ", {}, clear=True), \
             patch("app.domain_dns.provision_default_records") as provision:
            result = domain_dns.provision_website_defaults(uuid4())
        self.assertEqual(result["status"], "target_unavailable")
        provision.assert_not_called()

    def test_invalid_public_address_does_not_write_dns(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app import domain_dns

        cursor = MagicMock()
        cursor.fetchone.return_value = {"hostname": "example.test"}
        db = MagicMock()
        db.__enter__.return_value = db
        db.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_dns.connect", return_value=db), \
             patch.dict("os.environ", {"PICHO_PUBLIC_IPV4": "not-an-ip"}, clear=True), \
             patch("app.domain_dns.provision_default_records") as provision:
            result = domain_dns.provision_website_defaults(uuid4())
        self.assertEqual(result["status"], "target_invalid")
        provision.assert_not_called()


class DomainActivationHostingBridgeTests(unittest.TestCase):
    def test_active_ns_domain_is_registered_for_its_selected_site(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app.domain_activation import check_domain_activation

        connection_id, tenant_id, site_id = uuid4(), str(uuid4()), str(uuid4())
        read_cursor = MagicMock()
        read_cursor.fetchone.return_value = {
            "id": connection_id, "tenant_id": tenant_id, "site_id": site_id,
            "hostname": "axra.example", "connection_type": "ns",
            "status": "awaiting_nameserver_delegation", "provider_name": "cloudflare",
            "provider_zone_id": "zone-1", "nameservers": ["ns1.example", "ns2.example"],
        }
        write_cursor = MagicMock()
        write_cursor.fetchone.side_effect = [
            {"id": connection_id, "tenant_id": tenant_id, "hostname": "axra.example",
             "connection_type": "ns"},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
            {"status": "active", "published_release_id": None},
        ]
        read_db = MagicMock()
        read_db.__enter__.return_value = read_db
        read_db.cursor.return_value.__enter__.return_value = read_cursor
        write_db = MagicMock()
        write_db.__enter__.return_value = write_db
        write_db.cursor.return_value.__enter__.return_value = write_cursor

        with patch("app.domain_activation.connect", side_effect=[read_db, write_db]), \
             patch("app.domain_activation.cloudflare_dns._zone_request",
                   return_value={"result": {"status": "active"}}), \
             patch("app.domain_activation.public_nameservers",
                   return_value=["ns1.example", "ns2.example"]), \
             patch("app.domain_activation.authoritative_soa_seen", return_value=True), \
             patch("app.domain_activation.domain_dns.provision_website_defaults",
                   return_value={"status": "created", "records": []}) as provision_website:
            result = check_domain_activation(connection_id, tenant_id)

        self.assertEqual(result["status"], "active")
        self.assertEqual(result["hosting_status"], "awaiting_publication")
        self.assertEqual(result["website_routing_status"], "created")
        provision_website.assert_called_once_with(connection_id)
        hosting_insert = write_cursor.execute.call_args_list[1]
        self.assertIn("INSERT INTO picho_domains", hosting_insert.args[0])
        self.assertIn("ON CONFLICT(hostname) DO UPDATE", hosting_insert.args[0])
        self.assertIn("picho_domains.site_id IS NULL OR picho_domains.site_id=EXCLUDED.site_id", hosting_insert.args[0])
        self.assertEqual(hosting_insert.args[1][2], str(site_id))

    def test_active_ns_domain_auto_associates_only_single_eligible_site(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app.domain_activation import check_domain_activation

        connection_id, tenant_id, site_id = uuid4(), str(uuid4()), str(uuid4())
        read_cursor = MagicMock()
        read_cursor.fetchone.return_value = {
            "id": connection_id, "tenant_id": tenant_id, "site_id": None,
            "hostname": "axra.example", "connection_type": "ns",
            "status": "awaiting_nameserver_delegation", "provider_name": "cloudflare",
            "provider_zone_id": "zone-1", "nameservers": ["ns1.example", "ns2.example"],
        }
        write_cursor = MagicMock()
        write_cursor.fetchone.side_effect = [
            {"id": connection_id, "tenant_id": tenant_id, "hostname": "axra.example",
             "connection_type": "ns"},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
            {"status": "active", "published_release_id": "release-1"},
        ]
        write_cursor.fetchall.return_value = [{"id": site_id}]
        read_db = MagicMock()
        read_db.__enter__.return_value = read_db
        read_db.cursor.return_value.__enter__.return_value = read_cursor
        write_db = MagicMock()
        write_db.__enter__.return_value = write_db
        write_db.cursor.return_value.__enter__.return_value = write_cursor

        with patch("app.domain_activation.connect", side_effect=[read_db, write_db]), \
             patch("app.domain_activation.cloudflare_dns._zone_request",
                   return_value={"result": {"status": "active"}}), \
             patch("app.domain_activation.public_nameservers",
                   return_value=["ns1.example", "ns2.example"]), \
             patch("app.domain_activation.authoritative_soa_seen", return_value=True), \
             patch("app.domain_activation.domain_dns.provision_website_defaults",
                   return_value={"status": "created", "records": []}) as provision_website:
            result = check_domain_activation(connection_id, tenant_id)

        self.assertEqual(result["hosting_status"], "ready")
        self.assertEqual(result["website_routing_status"], "created")
        statements = [call.args[0] for call in write_cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE picho_domain_connections SET site_id=%s" in sql
                            for sql in statements))
        mapping_call = next(call for call in write_cursor.execute.call_args_list
                            if "INSERT INTO picho_domains" in call.args[0])
        self.assertEqual(mapping_call.args[1][2], str(site_id))

    def test_active_ns_domain_without_site_is_reported_as_unassigned(self):
        from unittest.mock import MagicMock, patch
        from uuid import uuid4
        from app.domain_activation import check_domain_activation

        connection_id, tenant_id = uuid4(), str(uuid4())
        read_cursor = MagicMock()
        read_cursor.fetchone.return_value = {
            "id": connection_id, "tenant_id": tenant_id, "site_id": None,
            "hostname": "axra.example", "connection_type": "ns",
            "status": "awaiting_nameserver_delegation", "provider_name": "cloudflare",
            "provider_zone_id": "zone-1", "nameservers": ["ns1.example", "ns2.example"],
        }
        write_cursor = MagicMock()
        write_cursor.fetchone.return_value = {
            "id": connection_id, "tenant_id": tenant_id, "hostname": "axra.example",
            "connection_type": "ns",
        }
        write_cursor.fetchall.return_value = []
        read_db = MagicMock()
        read_db.__enter__.return_value = read_db
        read_db.cursor.return_value.__enter__.return_value = read_cursor
        write_db = MagicMock()
        write_db.__enter__.return_value = write_db
        write_db.cursor.return_value.__enter__.return_value = write_cursor

        with patch("app.domain_activation.connect", side_effect=[read_db, write_db]), \
             patch("app.domain_activation.cloudflare_dns._zone_request",
                   return_value={"result": {"status": "active"}}), \
             patch("app.domain_activation.public_nameservers",
                   return_value=["ns1.example", "ns2.example"]), \
             patch("app.domain_activation.authoritative_soa_seen", return_value=True), \
             patch("app.domain_activation.domain_dns.provision_website_defaults",
                   return_value={"status": "created", "records": []}) as provision_website:
            result = check_domain_activation(connection_id, tenant_id)

        self.assertEqual(result["hosting_status"], "awaiting_site_assignment")
        self.assertFalse(any("INSERT INTO picho_domains" in call.args[0]
                             for call in write_cursor.execute.call_args_list))
