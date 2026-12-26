import unittest
from uuid import uuid4
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.domains import normalize_domain, verify_domain
from app.main import app


class DomainValidationTests(unittest.TestCase):
    def test_normalizes_case_and_trailing_dot(self):
        self.assertEqual(normalize_domain("WWW.Example.COM."), "www.example.com")

    def test_rejects_invalid_domain(self):
        for value in ("localhost", "-bad.example", "bad..example", "https://example.com"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_domain(value)


class DomainDnsResolverFailureTests(unittest.TestCase):
    @patch("app.domains.dns.resolver.Resolver", side_effect=OSError("resolver configuration unavailable"))
    @patch("app.domains._connect")
    def test_resolver_initialization_failure_keeps_domain_pending(self, connect, resolver):
        domain_id = uuid4()
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {
            "id": str(domain_id),
            "hostname": "apsire.co.in",
            "verification_token": "picho-verify=test-token",
            "status": "pending",
        }
        connect.return_value = connection

        result = verify_domain("tenant-test", domain_id)

        self.assertEqual(result["status"], "pending")
        self.assertFalse(result["verified"])
        resolver.assert_called_once_with()
        connect.assert_called_once_with()


class CustomerDomainApiTests(unittest.TestCase):
    def setUp(self):
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        self.tenant_id = tenant_id
        self.headers = {"Authorization":"Bearer "+token}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()

    @patch("app.main.create_domain")
    def test_create_domain_is_tenant_scoped(self, create):
        site_id = uuid4()
        create.return_value = {"id":str(uuid4()),"site_id":str(site_id),"hostname":"www.example.com","status":"pending"}
        response = self.client.post("/api/v1/customer/domains",headers=self.headers,
            json={"site_id":str(site_id),"hostname":"WWW.Example.com."})
        self.assertEqual(response.status_code,201)
        create.assert_called_once_with(self.tenant_id,site_id,"WWW.Example.com.")

    @patch("app.main.create_domain")
    def test_customer_can_register_domain_before_creating_a_website(self, create):
        create.return_value = {"id": str(uuid4()), "site_id": None,
                               "hostname": "www.example.com", "status": "pending"}
        response = self.client.post("/api/v1/customer/domains", headers=self.headers,
                                    json={"hostname": "www.example.com"})
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["site_id"])
        create.assert_called_once_with(self.tenant_id, None, "www.example.com")

    @patch("app.main.verify_domain")
    def test_domain_verification_uses_authenticated_tenant(self, verify):
        domain_id=uuid4()
        verify.return_value={"id":str(domain_id),"hostname":"www.example.com","status":"pending","verified":False}
        response=self.client.post(f"/api/v1/customer/domains/{domain_id}/verify",headers=self.headers)
        self.assertEqual(response.status_code,200)
        verify.assert_called_once_with(self.tenant_id,domain_id)

    def test_domain_routes_require_customer_identity(self):
        response=self.client.get("/api/v1/customer/domains")
        self.assertEqual(response.status_code,401)


    @patch("app.main.regenerate_domain_token")
    def test_customer_can_regenerate_pending_token(self, regenerate):
        domain_id = uuid4()
        regenerate.return_value = {"id": str(domain_id), "hostname": "www.example.com",
                                   "verification_token": "picho-verify=new-token", "status": "pending"}
        response = self.client.post(f"/api/v1/customer/domains/{domain_id}/regenerate-token",
                                    headers=self.headers)
        self.assertEqual(response.status_code, 200)
        regenerate.assert_called_once_with(self.tenant_id, domain_id, "customer@example.test")

    @patch("app.main.delete_pending_domain", return_value=True)
    def test_customer_can_delete_pending_domain(self, delete_domain):
        domain_id = uuid4()
        response = self.client.delete(f"/api/v1/customer/domains/{domain_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deleted"])
        delete_domain.assert_called_once_with(self.tenant_id, domain_id, "customer@example.test")

    @patch("app.main.delete_pending_domain", return_value=False)
    def test_customer_cannot_delete_verified_or_missing_domain(self, delete_domain):
        response = self.client.delete(f"/api/v1/customer/domains/{uuid4()}", headers=self.headers)
        self.assertEqual(response.status_code, 409)

    @patch("app.main.reassign_customer_domain")
    def test_customer_can_reassign_domain_within_tenant(self, reassign):
        domain_id, site_id = uuid4(), uuid4()
        reassign.return_value = {"id": str(domain_id), "site_id": str(site_id), "status": "verified"}
        response = self.client.patch(f"/api/v1/customer/domains/{domain_id}",
            json={"site_id": str(site_id)}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        reassign.assert_called_once_with(self.tenant_id, domain_id, site_id, "customer@example.test")

    @patch("app.main.reassign_customer_domain", side_effect=LookupError("site_not_found"))
    def test_customer_cannot_reassign_domain_to_another_tenant_site(self, reassign):
        response = self.client.patch(f"/api/v1/customer/domains/{uuid4()}",
            json={"site_id": str(uuid4())}, headers=self.headers)
        self.assertEqual(response.status_code, 404)

    @patch("app.main.reassign_customer_domain", side_effect=ValueError(
        "verified_domain_target_must_have_live_release"))
    def test_verified_domain_cannot_move_to_website_without_live_release(self, reassign):
        response = self.client.patch(f"/api/v1/customer/domains/{uuid4()}",
            json={"site_id": str(uuid4())}, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "verified_domain_target_must_have_live_release")

    def test_domain_reassignment_requires_customer_identity(self):
        response = self.client.patch(f"/api/v1/customer/domains/{uuid4()}",
            json={"site_id": str(uuid4())})
        self.assertEqual(response.status_code, 401)

    @patch("app.main.disable_customer_domain")
    def test_customer_can_disable_verified_domain_with_tenant_scope(self, disable):
        domain_id = uuid4()
        disable.return_value = {"id": str(domain_id), "status": "disabled"}
        response = self.client.post(f"/api/v1/customer/domains/{domain_id}/disable",
                                    headers=self.headers)
        self.assertEqual(response.status_code, 200)
        disable.assert_called_once_with(self.tenant_id, domain_id, "customer@example.test")

    @patch("app.main.delete_disabled_domain", return_value=True)
    def test_customer_can_delete_disabled_domain_with_tenant_scope(self, delete_domain):
        domain_id = uuid4()
        response = self.client.delete(f"/api/v1/customer/domains/{domain_id}/disabled",
                                      headers=self.headers)
        self.assertEqual(response.status_code, 200)
        delete_domain.assert_called_once_with(self.tenant_id, domain_id, "customer@example.test")

    @patch("app.main.delete_disabled_domain", return_value=False)
    def test_customer_cannot_delete_domain_without_disabling(self, delete_domain):
        response = self.client.delete(f"/api/v1/customer/domains/{uuid4()}/disabled",
                                      headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_domain_disable_and_disabled_delete_require_customer_identity(self):
        domain_id = uuid4()
        self.assertEqual(self.client.post(
            f"/api/v1/customer/domains/{domain_id}/disable").status_code, 401)
        self.assertEqual(self.client.delete(
            f"/api/v1/customer/domains/{domain_id}/disabled").status_code, 401)

    def test_customer_domain_recovery_routes_require_customer_identity(self):
        domain_id = uuid4()
        self.assertEqual(self.client.delete(f"/api/v1/customer/domains/{domain_id}").status_code, 401)
        self.assertEqual(self.client.post(f"/api/v1/customer/domains/{domain_id}/regenerate-token").status_code, 401)




class OperatorDomainApiTests(unittest.TestCase):
    def setUp(self):
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()

    @patch("app.main.admin_delete_domain", return_value=True)
    def test_operator_can_delete_pending_domain(self, delete_domain):
        domain_id = uuid4()
        response = self.client.delete(f"/api/v1/admin/domains/{domain_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        delete_domain.assert_called_once_with(domain_id, actor="operator@example.test", force=False)

    @patch("app.main.admin_delete_domain", return_value=True)
    def test_operator_must_explicitly_force_delete_verified_domain(self, delete_domain):
        domain_id = uuid4()
        response = self.client.delete(f"/api/v1/admin/domains/{domain_id}?force=true", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        delete_domain.assert_called_once_with(domain_id, actor="operator@example.test", force=True)

    def test_operator_domain_delete_requires_operator_identity(self):
        domain_id = uuid4()
        customer_token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.delete(f"/api/v1/admin/domains/{domain_id}",
            headers={"Authorization": "Bearer " + customer_token})
        self.assertEqual(response.status_code, 403)



if __name__ == "__main__":
    unittest.main()
