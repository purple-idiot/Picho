import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.domain_connections import (
    create_domain_connection, list_domain_connections, txt_challenge_matches,
    txt_challenge_status, _website_dns_instructions, get_txt_domain_dns_instructions,
    project_verified_domain_connection, assign_domain_connection_site,
)
from app.main import app


class DomainConnectionApiTests(unittest.TestCase):
    def setUp(self):
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    @patch("app.domain_connections._connect")
    def test_internal_website_mapping_does_not_block_domain_connection_registration(self, connect):
        connection_id = uuid4()
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            None,  # no independently registered mail domain
            None,  # no existing domain connection
            {
                "id": str(connection_id),
                "tenant_id": self.tenant_id,
                "hostname": "example.com",
                "connection_type": "ns",
                "status": "pending_zone_provisioning",
            },
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        connect.return_value = connection

        result = create_domain_connection(self.tenant_id, "example.com", "ns")

        self.assertEqual(result["id"], str(connection_id))
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any("picho_mail_domains" in sql for sql in statements))
        self.assertFalse(any("picho_domains" in sql for sql in statements))

    @patch("app.domain_connections.provision_ns_domain_connection")
    @patch("app.domain_connections.create_domain_connection")
    def test_customer_ns_registration_persists_intent_without_provider_side_effects(self, create, provision):
        connection_id = uuid4()
        create.return_value = {"id": str(connection_id), "hostname": "example.com",
                               "connection_type": "ns", "status": "pending_zone_provisioning",
                               "verification_token": None}
        provision.return_value = {"id": str(connection_id), "hostname": "example.com",
                                  "connection_type": "ns", "status": "awaiting_nameserver_delegation",
                                  "provider_name": "cloudflare", "provider_zone_id": "zone-test",
                                  "nameservers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"]}
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "Example.com", "connection_type": "ns"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "pending_zone_provisioning")
        create.assert_called_once_with(self.tenant_id, "Example.com", "ns", None)
        provision.assert_not_called()

    @patch("app.domain_connections.create_domain_connection")
    def test_customer_can_register_txt_connection(self, create):
        create.return_value = {"hostname": "example.com", "connection_type": "txt",
                               "status": "pending_txt_verification", "verification_token": "picho-verify:test"}
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "example.com", "connection_type": "txt"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "pending_txt_verification")

    def test_registration_requires_customer_identity(self):
        self.assertEqual(self.client.post("/api/v1/customer/domain-connections",
            json={"hostname": "example.com", "connection_type": "txt"}).status_code, 401)

    def test_invalid_connection_type_is_rejected(self):
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "example.com", "connection_type": "cloudflare"})
        self.assertEqual(response.status_code, 422)


    @patch("app.domain_connections.get_txt_domain_dns_instructions")
    def test_customer_can_read_external_txt_dns_instructions(self, instructions):
        connection_id = uuid4()
        instructions.return_value = {
            "id": str(connection_id), "domain": "example.com",
            "connection_type": "txt", "record_type": "TXT",
            "record_name": "_picho-verification.example.com",
            "record_value": "picho-verify:challenge",
            "dns_management": "external_customer_managed",
            "picho_dns_writes": False,
        }
        response = self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-instructions",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["record_type"], "TXT")
        self.assertFalse(response.json()["picho_dns_writes"])
        instructions.assert_called_once_with(self.tenant_id, connection_id)

    @patch("app.domain_connections.verify_domain_connection")
    def test_customer_can_request_external_txt_verification(self, verify):
        connection_id = uuid4()
        verify.return_value = {
            "id": str(connection_id), "domain": "example.com",
            "connection_type": "txt", "status": "active", "verified": True,
        }
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/verify",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        verify.assert_called_once_with(self.tenant_id, connection_id)

    def test_txt_challenge_requires_exact_value(self):
        self.assertTrue(txt_challenge_matches(
            "picho-verify:challenge", ["other=value", "picho-verify:challenge"]
        ))
        self.assertFalse(txt_challenge_matches(
            "picho-verify:challenge", ["prefix-picho-verify:challenge"]
        ))
        self.assertFalse(txt_challenge_matches("picho-verify:challenge", []))

    def test_txt_dns_routes_require_customer_identity(self):
        connection_id = uuid4()
        self.assertEqual(self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-instructions"
        ).status_code, 401)
        self.assertEqual(self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/verify"
        ).status_code, 401)


    def test_txt_challenge_status_distinguishes_missing_conflict_and_resolver_failure(self):
        token = "picho-verify=challenge"
        self.assertEqual(txt_challenge_status(token, [token]), "verified")
        self.assertEqual(txt_challenge_status(token, []), "missing")
        self.assertEqual(txt_challenge_status(token, ["picho-verify=other"]), "conflict")
        self.assertEqual(txt_challenge_status(token, None), "unavailable")

    def test_website_dns_instructions_use_configured_public_target_without_writes(self):
        with patch.dict("os.environ", {"PICHO_PUBLIC_BASE_URL": "https://hosting.picho.example"}):
            result = _website_dns_instructions("customer.example", str(uuid4()))
        self.assertEqual(result["status"], "instructions_available")
        self.assertEqual(result["record_value"], "hosting.picho.example")
        self.assertFalse(result["picho_dns_writes"])
        self.assertIn("ALIAS/ANAME", result["record_type"])

    def test_website_dns_instructions_fail_closed_when_public_target_missing(self):
        with patch.dict("os.environ", {"PICHO_PUBLIC_BASE_URL": ""}):
            result = _website_dns_instructions("customer.example", str(uuid4()))
        self.assertEqual(result["status"], "target_unavailable")
        self.assertNotIn("record_value", result)

    def test_website_dns_instructions_do_not_emit_self_referential_target(self):
        with patch.dict("os.environ", {"PICHO_PUBLIC_BASE_URL": "https://customer.example"}):
            result = _website_dns_instructions("customer.example", str(uuid4()))
        self.assertEqual(result["status"], "target_unavailable")

    def test_website_dns_instructions_report_unassociated_domain(self):
        result = _website_dns_instructions("customer.example", None)
        self.assertEqual(result["status"], "not_associated")

    def test_txt_instructions_include_site_and_external_mail_guidance(self):
        connection_id = uuid4()
        site_id = uuid4()
        row = {
            "id": connection_id, "hostname": "customer.example", "site_id": site_id,
            "connection_type": "txt", "status": "pending_txt_verification",
            "verification_token": "picho-verify=challenge",
        }
        cursor = MagicMock()
        cursor.fetchone.return_value = row
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_connections._connect", return_value=connection), patch.dict(
            "os.environ", {"PICHO_PUBLIC_BASE_URL": "https://hosting.picho.example"}
        ):
            result = get_txt_domain_dns_instructions(self.tenant_id, connection_id)
        self.assertEqual(result["website_dns"]["record_value"], "hosting.picho.example")
        self.assertIn("/dns/records", result["mail_dns"]["instructions_endpoint"])
        self.assertFalse(result["picho_dns_writes"])


    @patch("app.domain_connections._connect")
    def test_operator_can_list_domain_connection_inventory(self, connect):
        operator_token = issue_access_token(
            "operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes",
        )
        cursor = MagicMock()
        cursor.fetchall.return_value = [{
            "id": str(uuid4()), "tenant_id": str(uuid4()),
            "hostname": "example.test", "connection_type": "ns",
            "status": "awaiting_nameserver_delegation", "tenant_name": "Example",
        }]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        connect.return_value = connection
        response = self.client.get(
            "/api/v1/admin/domain-connections",
            headers={"Authorization": "Bearer " + operator_token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["hostname"], "example.test")
        self.assertEqual(response.json()[0]["tenant_name"], "Example")

    def test_customer_cannot_read_operator_domain_inventory(self):
        response = self.client.get(
            "/api/v1/admin/domain-connections", headers=self.headers
        )
        self.assertEqual(response.status_code, 403)



class VerifiedDomainWebsiteProjectionTests(unittest.TestCase):
    def test_verified_txt_domain_maps_to_its_published_site(self):
        tenant_id, domain_id, site_id = str(uuid4()), str(uuid4()), str(uuid4())
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            {"id": domain_id, "site_id": site_id, "hostname": "example.test",
             "connection_type": "txt", "status": "active"},
            {"status": "active", "published_release_id": str(uuid4())},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_connections._connect", return_value=connection):
            result = project_verified_domain_connection(tenant_id, UUID(domain_id))
        self.assertEqual(result["hosting_status"], "ready")
        self.assertTrue(any("INSERT INTO picho_domains" in call.args[0]
                            for call in cursor.execute.call_args_list))

    def test_verified_domain_waits_for_site_publication(self):
        tenant_id, domain_id, site_id = str(uuid4()), str(uuid4()), str(uuid4())
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            {"id": domain_id, "site_id": site_id, "hostname": "example.test",
             "connection_type": "txt", "status": "active"},
            {"status": "active", "published_release_id": None},
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_connections._connect", return_value=connection):
            result = project_verified_domain_connection(tenant_id, UUID(domain_id))
        self.assertEqual(result["hosting_status"], "awaiting_publication")
        self.assertTrue(any("INSERT INTO picho_domains" in call.args[0]
                            for call in cursor.execute.call_args_list))

    def test_customer_can_assign_active_domain_to_published_site(self):
        tenant_id, domain_id, site_id = str(uuid4()), str(uuid4()), str(uuid4())
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            {"id": domain_id, "site_id": None, "hostname": "example.test",
             "connection_type": "txt", "status": "active"},
            {"id": site_id, "status": "active", "published_release_id": str(uuid4())},
            None,
            {"tenant_id": tenant_id, "site_id": site_id, "status": "verified"},
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch("app.domain_connections._connect", return_value=connection):
            result = assign_domain_connection_site(tenant_id, UUID(domain_id), UUID(site_id))
        self.assertEqual(result["site_id"], site_id)
        self.assertEqual(result["hosting_status"], "ready")
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE picho_domain_connections SET site_id" in sql for sql in statements))
        self.assertTrue(any("INSERT INTO picho_domains" in sql for sql in statements))


if __name__ == "__main__":
    unittest.main()


class ExternalTxtResolverTests(unittest.TestCase):
    def test_resolver_returns_exact_public_txt_values(self):
        from app import domain_connections
        answer = MagicMock()
        answer.strings = [b"picho-verify:", b"challenge"]
        resolver = MagicMock()
        resolver.resolve.return_value = [answer]
        with patch("app.domain_connections.dns.resolver.Resolver", return_value=resolver):
            result = domain_connections._resolve_txt_values("_picho-verification.example.test")
        self.assertEqual(result, ["picho-verify:challenge"])
        self.assertEqual(resolver.lifetime, 5.0)
        self.assertEqual(resolver.timeout, 2.0)
        resolver.resolve.assert_called_once_with("_picho-verification.example.test", "TXT")

    def test_nxdomain_and_noanswer_are_reported_as_missing(self):
        import dns.resolver
        from app import domain_connections
        for error in (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            with self.subTest(error=error.__name__):
                resolver = MagicMock()
                resolver.resolve.side_effect = error()
                with patch("app.domain_connections.dns.resolver.Resolver", return_value=resolver):
                    self.assertEqual(
                        domain_connections._resolve_txt_values("_picho-verification.example.test"), []
                    )

    def test_transient_resolver_failure_is_unavailable_not_missing(self):
        import dns.exception
        from app import domain_connections
        resolver = MagicMock()
        resolver.resolve.side_effect = dns.exception.Timeout("temporary resolver timeout")
        with patch("app.domain_connections.dns.resolver.Resolver", return_value=resolver):
            result = domain_connections._resolve_txt_values("_picho-verification.example.test")
        self.assertIsNone(result)

    def test_invalid_txt_response_is_not_treated_as_verification(self):
        from app import domain_connections
        answer = MagicMock()
        answer.strings = [b"wrong-challenge"]
        resolver = MagicMock()
        resolver.resolve.return_value = [answer]
        with patch("app.domain_connections.dns.resolver.Resolver", return_value=resolver):
            values = domain_connections._resolve_txt_values("_picho-verification.example.test")
        self.assertEqual(values, ["wrong-challenge"])
        self.assertEqual(domain_connections.txt_challenge_status("picho-verify:challenge", values), "conflict")

class CustomerNameserverProvisioningApiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    @patch("app.domain_connections.provision_ns_domain_connection")
    def test_customer_can_request_its_own_cloudflare_nameservers(self, provision):
        connection_id = uuid4()
        provision.return_value = {
            "id": str(connection_id), "hostname": "example.test",
            "connection_type": "ns", "status": "awaiting_nameserver_delegation",
            "provider_name": "cloudflare", "provider_zone_id": "zone-test",
            "nameservers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"],
        }
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/provision-zone",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["nameservers"], [
            "ada.ns.cloudflare.com", "bob.ns.cloudflare.com"
        ])
        provision.assert_called_once_with(connection_id, self.tenant_id)

    def test_customer_nameserver_provisioning_requires_customer_identity(self):
        connection_id = uuid4()
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/provision-zone"
        )
        self.assertEqual(response.status_code, 401)


class CustomerDomainConnectionRemovalApiTests(unittest.TestCase):
    def setUp(self):
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    @patch("app.domain_connections.remove_domain_connection")
    def test_customer_can_remove_own_pending_domain_registration(self, remove):
        connection_id = uuid4()
        remove.return_value = {"id": str(connection_id), "status": "disabled", "removed": True}
        response = self.client.delete(
            f"/api/v1/customer/domain-connections/{connection_id}",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["removed"])
        remove.assert_called_once_with(connection_id, self.tenant_id)

    def test_customer_domain_removal_requires_customer_identity(self):
        response = self.client.delete(f"/api/v1/customer/domain-connections/{uuid4()}")
        self.assertEqual(response.status_code, 401)

    @patch("app.domain_connections.remove_domain_connection", side_effect=ValueError(
        "active_domain_connection_must_be_disabled_first"
    ))
    def test_active_domain_connection_cannot_be_removed(self, remove):
        response = self.client.delete(
            f"/api/v1/customer/domain-connections/{uuid4()}",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "active_domain_connection_must_be_disabled_first")


class DomainConnectionReactivationTests(unittest.TestCase):
    def test_readding_removed_ns_domain_reuses_existing_zone_and_connection(self):
        connection_id = str(uuid4())
        tenant_id = str(uuid4())
        existing = {
            "id": connection_id, "tenant_id": tenant_id,
            "connection_type": "ns", "status": "disabled",
            "provider_zone_id": "existing-cloudflare-zone",
        }
        reactivated = {
            "id": connection_id, "tenant_id": tenant_id, "hostname": "example.test",
            "connection_type": "ns", "status": "awaiting_nameserver_delegation",
            "provider_zone_id": "existing-cloudflare-zone",
            "nameservers": ["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"],
        }
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [None, existing, reactivated]
        with patch("app.domain_connections._connect", return_value=connection):
            result = create_domain_connection(tenant_id, "example.test", "ns")
        self.assertEqual(result["id"], connection_id)
        self.assertEqual(result["status"], "awaiting_nameserver_delegation")
        self.assertEqual(result["provider_zone_id"], "existing-cloudflare-zone")
        statements = [item.args[0] for item in cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE picho_domain_connections" in statement for statement in statements))
        self.assertFalse(any("DELETE FROM" in statement for statement in statements))

    def test_remove_marks_pending_connection_disabled_without_deleting_dns_or_audit(self):
        from app.domain_connections import remove_domain_connection
        connection_id = uuid4()
        tenant_id = str(uuid4())
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [
            {"id": connection_id, "status": "failed"},
            {"id": connection_id, "status": "disabled"},
        ]
        with patch("app.domain_connections._connect", return_value=connection):
            result = remove_domain_connection(connection_id, tenant_id)
        self.assertTrue(result["removed"])
        self.assertEqual(result["status"], "disabled")
        statements = [item.args[0] for item in cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE picho_domain_connections SET status='disabled'" in statement for statement in statements))
        self.assertFalse(any("DELETE FROM" in statement for statement in statements))

    def test_removed_domain_with_existing_cloudflare_zone_cannot_switch_to_txt(self):
        tenant_id = str(uuid4())
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [
            None,
            {"id": str(uuid4()), "tenant_id": tenant_id, "connection_type": "ns",
             "status": "disabled", "provider_zone_id": "existing-cloudflare-zone"},
        ]
        with patch("app.domain_connections._connect", return_value=connection):
            with self.assertRaisesRegex(ValueError, "existing_cloudflare_zone_requires_ns_mode"):
                create_domain_connection(tenant_id, "example.test", "txt")



class TypeAwareDomainVerificationTests(unittest.TestCase):
    def setUp(self):
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    def _connection_type(self, connection_type):
        cursor = MagicMock()
        cursor.fetchone.return_value = {"connection_type": connection_type}
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        return connection

    @patch("app.domain_connections.verify_txt_domain_connection")
    @patch("app.domain_connections._connect")
    def test_dispatches_txt_connection_to_txt_challenge(self, connect, verify_txt):
        from app.domain_connections import verify_domain_connection
        connection_id = uuid4()
        connect.return_value = self._connection_type("txt")
        expected = {"id": str(connection_id), "connection_type": "txt", "verified": True}
        verify_txt.return_value = expected
        self.assertEqual(verify_domain_connection(self.tenant_id, connection_id), expected)
        verify_txt.assert_called_once_with(self.tenant_id, connection_id)

    @patch("app.domain_activation.check_domain_activation")
    @patch("app.domain_connections._connect")
    def test_dispatches_ns_connection_to_nameserver_activation(self, connect, check_ns):
        from app.domain_connections import verify_domain_connection
        connection_id = uuid4()
        connect.return_value = self._connection_type("ns")
        expected = {"id": str(connection_id), "status": "active", "authoritative_soa": True}
        check_ns.return_value = expected
        self.assertEqual(verify_domain_connection(self.tenant_id, connection_id), expected)
        check_ns.assert_called_once_with(connection_id, self.tenant_id)

    @patch("app.domain_connections.verify_domain_connection")
    def test_shared_verify_endpoint_dispatches_ns_connection(self, verify):
        connection_id = uuid4()
        verify.return_value = {
            "id": str(connection_id), "hostname": "example.test",
            "status": "active", "authoritative_soa": True,
        }
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/verify",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "active")
        verify.assert_called_once_with(self.tenant_id, connection_id)

    @patch("app.domain_connections._connect")
    def test_shared_verify_endpoint_returns_not_found_for_unknown_connection(self, connect):
        from app.domain_connections import verify_domain_connection
        cursor = MagicMock()
        cursor.__enter__.return_value = cursor
        cursor.fetchone.return_value = None
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value = cursor
        connect.return_value = connection
        self.assertIsNone(verify_domain_connection(self.tenant_id, uuid4()))
