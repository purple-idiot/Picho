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
            {"id": connection_id, "tenant_id": tenant_id, "site_id": site_id,
             "hostname": "axra.example", "connection_type": "ns"},
            {"status": "active", "published_release_id": uuid4()},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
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
             patch("app.domain_activation.authoritative_soa_seen", return_value=True):
            result = check_domain_activation(connection_id, tenant_id)

        self.assertEqual(result["status"], "active")
        self.assertEqual(result["hosting_status"], "ready")
        hosting_inserts = [
            call for call in write_cursor.execute.call_args_list
            if "INSERT INTO picho_domains" in call.args[0]
        ]
        self.assertEqual(len(hosting_inserts), 2)
        self.assertEqual(hosting_inserts[0].args[1][3], "axra.example")
        self.assertEqual(hosting_inserts[1].args[1][3], "www.axra.example")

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
             patch("app.domain_activation.authoritative_soa_seen", return_value=True):
            result = check_domain_activation(connection_id, tenant_id)

        self.assertEqual(result["hosting_status"], "awaiting_site_assignment")
        self.assertFalse(any("INSERT INTO picho_domains" in call.args[0]
                             for call in write_cursor.execute.call_args_list))


class WebsiteDNSProvisioningTests(unittest.TestCase):
    def test_creates_apex_and_www_a_records(self):
        from unittest.mock import patch
        from app.domain_activation import provision_website_dns_records
        with patch("app.domain_activation.cloudflare_dns.list_zone_records", return_value=[]), \
             patch("app.domain_activation.cloudflare_dns.create_zone_record",
                   side_effect=[{"created": True}, {"created": True}]) as create:
            result = provision_website_dns_records("zone-1", "example.test", "203.0.113.10")
        self.assertEqual(result, {
            "example.test": "created", "www.example.test": "created"
        })
        self.assertEqual(create.call_count, 2)
        self.assertEqual(create.call_args_list[0].args[1]["type"], "A")
        self.assertEqual(create.call_args_list[0].args[1]["name"], "example.test")
        self.assertEqual(create.call_args_list[1].args[1]["name"], "www.example.test")
        self.assertEqual(create.call_args_list[0].args[1]["content"], "203.0.113.10")

    def test_reuses_exact_records_and_does_not_rewrite_them(self):
        from unittest.mock import patch
        from app.domain_activation import provision_website_dns_records
        with patch("app.domain_activation.cloudflare_dns.list_zone_records",
                   side_effect=[
                       [{"type": "A", "content": "203.0.113.10"}],
                       [{"type": "A", "content": "203.0.113.10"}],
                   ]), \
             patch("app.domain_activation.cloudflare_dns.create_zone_record") as create:
            result = provision_website_dns_records("zone-1", "example.test", "203.0.113.10")
        self.assertEqual(set(result.values()), {"already_configured"})
        create.assert_not_called()

    def test_conflicting_customer_records_are_left_untouched(self):
        from unittest.mock import patch
        from app.domain_activation import provision_website_dns_records
        with patch("app.domain_activation.cloudflare_dns.list_zone_records",
                   side_effect=[
                       [{"type": "A", "content": "198.51.100.7"}],
                       [],
                   ]), \
             patch("app.domain_activation.cloudflare_dns.create_zone_record",
                   return_value={"created": True}) as create:
            result = provision_website_dns_records("zone-1", "example.test", "203.0.113.10")
        self.assertEqual(result["example.test"], "conflict_requires_review")
        self.assertEqual(result["www.example.test"], "created")
        self.assertEqual(create.call_count, 1)
        self.assertEqual(create.call_args.args[1]["name"], "www.example.test")

    def test_rejects_non_ipv4_targets(self):
        from app.domain_activation import provision_website_dns_records
        for address in ("not-an-ip", "2001:db8::1"):
            with self.assertRaisesRegex(ValueError, "website_ipv4_target_invalid"):
                provision_website_dns_records("zone-1", "example.test", address)
