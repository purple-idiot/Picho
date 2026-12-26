import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.auth import issue_access_token, verify_access_token
from app.customers import hash_password, verify_password
from app.main import app


class CustomerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_BOOTSTRAP_EMAIL":"operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD":"operator-test-password",
            "PICHO_AUTH_SECRET":"test-only-secret-with-at-least-32-bytes",
        })
        self.env.start()
        self.login_limit = patch("app.main.enforce_login_rate_limit")
        self.registration_limit = patch("app.main.enforce_registration_rate_limit")
        self.resend_limit = patch("app.main.enforce_verification_resend_rate_limit")
        self.mfa_check = patch("app.main.mfa_is_enabled", return_value=False)
        self.mfa_check.start()
        self.mfa_challenge_registration = patch("app.main.register_mfa_challenge")
        self.mfa_challenge_registration.start()
        self.password_reset_limit = patch("app.main.enforce_password_reset_rate_limit")
        self.password_reset_limit.start()
        self.login_limit.start()
        self.registration_limit.start()
        self.resend_limit.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.session_creation_patch = patch("app.main.create_session", return_value="00000000-0000-4000-8000-000000000001")
        self.session_creation = self.session_creation_patch.start()
        self.account_status_patch = patch("app.main.set_customer_account_status", return_value={
            "status": "updated", "customer_id": str(uuid4()), "previous_status": "active",
            "account_status": "suspended", "revoked_sessions": 1,
        })
        self.account_status = self.account_status_patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.login_limit.stop()
        self.registration_limit.stop()
        self.resend_limit.stop()
        self.password_reset_limit.stop()
        self.mfa_check.stop()
        self.mfa_challenge_registration.stop()
        self.session_validation.stop()
        self.session_creation_patch.stop()
        self.account_status_patch.stop()
        self.env.stop()

    def test_password_verifier_rejects_unbounded_or_malformed_parameters(self):
        from app.customers import verify_password
        self.assertFalse(verify_password("password", "pbkdf2_sha256$999999999999$00112233445566778899aabbccddeeff$" + "00" * 32))
        self.assertFalse(verify_password("password", "pbkdf2_sha256$310000$00$" + "00" * 32))

    def test_password_hash_is_salted_and_verifiable(self):
        first = hash_password("long-customer-password")
        second = hash_password("long-customer-password")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("long-customer-password", first))
        self.assertFalse(verify_password("incorrect-password", first))

    @patch("app.main.update_site")
    def test_customer_can_update_site_metadata_with_tenant_scope(self, update):
        site_id = uuid4()
        tenant_id = str(uuid4())
        update.return_value = {"id": str(site_id), "name": "Updated site", "slug": "updated-site",
                               "plan": "dedicated", "status": "active"}
        response = self.client.patch(f"/api/v1/customer/sites/{site_id}", json={
            "name": "Updated site", "slug": "updated-site", "plan": "dedicated"
        }, headers={"Authorization": "Bearer " + issue_access_token(
            "customer@example.test", "customer", "test-only-secret-with-at-least-32-bytes",
            tenant_id=tenant_id)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Updated site")
        self.assertEqual(update.call_args.args[0], tenant_id)
        self.assertEqual(update.call_args.args[1], str(site_id))
        self.assertEqual(update.call_args.args[5], "customer@example.test")

    @patch("app.main.update_site", return_value=None)
    def test_customer_cannot_update_site_outside_tenant(self, update):
        site_id = uuid4()
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.patch(f"/api/v1/customer/sites/{site_id}", json={
            "name": "Updated site", "slug": "updated-site", "plan": "shared"
        }, headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 404)

    @patch("app.main.delete_empty_site", return_value="deleted")
    def test_customer_can_delete_empty_site_with_tenant_scope(self, delete_site):
        site_id = uuid4()
        tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        response = self.client.delete(f"/api/v1/customer/sites/{site_id}",
                                      headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200)
        delete_site.assert_called_once_with(tenant_id, str(site_id), "customer@example.test")

    @patch("app.main.delete_empty_site", return_value="has_dependencies")
    def test_customer_cannot_delete_site_with_resources(self, delete_site):
        site_id = uuid4()
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.delete(f"/api/v1/customer/sites/{site_id}",
                                      headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 409)

    @patch("app.main.delete_empty_site", return_value="not_found")
    def test_customer_cannot_delete_site_outside_tenant(self, delete_site):
        site_id = uuid4()
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.delete(f"/api/v1/customer/sites/{site_id}",
                                      headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 404)

    @patch("app.main.transition_site_status", return_value="suspended")
    def test_customer_can_suspend_active_site_with_tenant_scope(self, transition):
        site_id = uuid4()
        tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/suspend",
                                    headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200)
        transition.assert_called_once_with(tenant_id, str(site_id), "suspended", "customer@example.test")

    @patch("app.main.transition_site_status", return_value="active")
    def test_customer_can_reactivate_suspended_site_with_tenant_scope(self, transition):
        site_id = uuid4()
        tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/reactivate",
                                    headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200)
        transition.assert_called_once_with(tenant_id, str(site_id), "active", "customer@example.test")

    @patch("app.main.transition_site_status", return_value="not_reactivatable")
    def test_customer_cannot_reactivate_site_without_published_release(self, transition):
        site_id = uuid4()
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/reactivate",
                                    headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 409)

    def test_site_suspend_and_reactivate_require_customer_identity(self):
        site_id = uuid4()
        self.assertEqual(self.client.post(f"/api/v1/customer/sites/{site_id}/suspend").status_code, 401)
        self.assertEqual(self.client.post(f"/api/v1/customer/sites/{site_id}/reactivate").status_code, 401)

    def test_site_delete_requires_customer_identity(self):
        self.assertEqual(self.client.delete(f"/api/v1/customer/sites/{uuid4()}").status_code, 401)

    def test_site_update_requires_customer_identity(self):
        response = self.client.patch(f"/api/v1/customer/sites/{uuid4()}", json={
            "name": "Updated site", "slug": "updated-site", "plan": "shared"
        })
        self.assertEqual(response.status_code, 401)

    def test_customer_token_requires_tenant_claim(self):
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        payload = verify_access_token(token, "test-only-secret-with-at-least-32-bytes")
        self.assertEqual(payload["role"], "customer")
        self.assertTrue(payload["tenant_id"])

    @patch("app.main.send_verification_email")
    def test_public_customer_registration_is_disabled(self, send_email):
        response = self.client.post("/api/v1/customers/register", json={
            "email":"customer@example.test", "password":"long-customer-password",
            "workspace_name":"Acme Workspace", "workspace_slug":"acme"
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "customer_self_registration_disabled")
        send_email.assert_not_called()

    @patch("app.main.send_verification_email")
    @patch("app.main.create_customer")
    def test_operator_provisions_active_customer_without_email(self, create, send_email):
        tenant_id = str(uuid4())
        create.return_value = {
            "customer_id": str(uuid4()), "email": "new-owner@example.test",
            "tenant_id": tenant_id, "tenant_name": "Acme Workspace",
            "tenant_slug": "acme-workspace", "hosting_plan_slug": "picho-test-shared",
            "role": "customer",
        }
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.post("/api/v1/admin/customers", json={
            "email": "new-owner@example.test", "password": "temporary-password-123",
            "workspace_name": "Acme Workspace", "workspace_slug": "acme-workspace",
            "hosting_plan_slug": "picho-test-shared",
        }, headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["status"], "active")
        create.assert_called_once_with(
            "new-owner@example.test", "temporary-password-123",
            "Acme Workspace", "acme-workspace", "picho-test-shared"
        )
        send_email.assert_not_called()

    @patch("app.main.verify_customer_email_token", return_value=True)
    def test_verification_consumes_token_and_confirms_email(self, verify):
        response = self.client.post("/api/v1/customers/verify-email",
            data={"token":"a-valid-test-verification-token"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Email verified", response.text)
        verify.assert_called_once_with("a-valid-test-verification-token")

    @patch("app.main.authenticate_customer", return_value={
        "sub":"customer@example.test","tenant_id":str(uuid4()),"email_verified":False,
        "account_status":"active"})
    def test_active_customer_can_login_without_email_verification(self, authenticate):
        response = self.client.post("/api/v1/auth/login", json={
            "email":"customer@example.test","password":"long-customer-password"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "customer")
        self.assertIn("access_token", response.json())

    @patch("app.main.authenticate_customer", return_value={
        "sub":"customer@example.test","tenant_id":str(uuid4()),"email_verified":True,
        "account_status":"active"})
    def test_verified_customer_can_login(self, authenticate):
        response = self.client.post("/api/v1/customers/token", json={
            "email":"customer@example.test","password":"long-customer-password"})
        self.assertEqual(response.status_code, 200)
        payload = verify_access_token(response.json()["access_token"],
            "test-only-secret-with-at-least-32-bytes")
        self.assertTrue(payload["email_verified"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["pragma"], "no-cache")

    @patch("app.main.authenticate_customer", return_value={
        "sub":"customer@example.test","tenant_id":str(uuid4()),"email_verified":True,
        "account_status":"suspended"})
    def test_suspended_customer_cannot_login(self, authenticate):
        response = self.client.post("/api/v1/customers/token", json={
            "email":"customer@example.test","password":"long-customer-password"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "customer_account_inactive")

    @patch("app.main.authenticate_customer", return_value={
        "sub":"customer@example.test","tenant_id":str(uuid4()),"email_verified":True,
        "account_status":"active"})
    @patch("app.main.mfa_is_enabled", return_value=True)
    def test_customer_login_requires_second_factor_when_enabled(self, mfa_enabled, authenticate):
        response = self.client.post("/api/v1/customers/token", json={
            "email":"customer@example.test","password":"long-customer-password"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["mfa_required"])
        self.assertNotIn("access_token", response.json())
        self.session_creation.assert_not_called()

    @patch("app.main.create_password_reset_for_email", return_value=None)
    def test_password_reset_request_does_not_disclose_unknown_email(self, create_token):
        response = self.client.post("/api/v1/customers/password-reset/request", json={"email":"unknown@example.test"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "accepted")
        self.assertIn("If an eligible account exists", response.json()["message"])
        create_token.assert_called_once_with("unknown@example.test")

    @patch("app.main.send_password_reset_email")
    @patch("app.main.create_password_reset_for_email", return_value=("customer@example.test", "one-time-reset-token-12345678901234567890"))
    def test_password_reset_request_sends_email_for_eligible_customer(self, create_token, send_email):
        response = self.client.post("/api/v1/customers/password-reset/request", json={"email":"customer@example.test"})
        self.assertEqual(response.status_code, 202)
        send_email.assert_called_once_with("customer@example.test", "one-time-reset-token-12345678901234567890")

    @patch("app.main.send_password_reset_email", side_effect=RuntimeError("SMTP unavailable"))
    @patch("app.main.create_password_reset_for_email", return_value=("customer@example.test", "one-time-reset-token-12345678901234567890"))
    def test_password_reset_request_does_not_disclose_delivery_failure(self, create_token, send_email):
        response = self.client.post("/api/v1/customers/password-reset/request", json={"email":"customer@example.test"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "accepted")

    @patch("app.main.enforce_password_reset_rate_limit", side_effect=HTTPException(
        status_code=429, detail="too_many_password_reset_attempts", headers={"Retry-After":"90"}))
    def test_password_reset_request_rate_limit_returns_retry_after(self, rate_limit):
        response = self.client.post("/api/v1/customers/password-reset/request",
            json={"email":"customer@example.test"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "90")

    @patch("app.main.reset_customer_password", return_value=True)
    def test_password_reset_completion_accepts_valid_token(self, reset):
        response = self.client.post("/api/v1/customers/password-reset/complete", json={
            "token":"one-time-reset-token-12345678901234567890","password":"a-new-strong-password-2026"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "password_updated")
        self.assertEqual(response.headers["cache-control"], "no-store")
        reset.assert_called_once_with("one-time-reset-token-12345678901234567890", "a-new-strong-password-2026")

    @patch("app.main.reset_customer_password", return_value=False)
    def test_password_reset_completion_rejects_invalid_token(self, reset):
        response = self.client.post("/api/v1/customers/password-reset/complete", json={
            "token":"one-time-reset-token-12345678901234567890","password":"a-new-strong-password-2026"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "password_reset_invalid_or_expired")

    def test_password_reset_completion_rejects_short_password(self):
        response = self.client.post("/api/v1/customers/password-reset/complete", json={
            "token":"one-time-reset-token-12345678901234567890","password":"too-short"})
        self.assertEqual(response.status_code, 422)

    def test_password_reset_page_uses_fragment_token_and_no_store(self):
        response = self.client.get("/api/v1/customers/password-reset")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("location.hash", response.text)
        self.assertIn("password-reset/complete", response.text)

    @patch("app.main.create_pending_customer_verification_for_email", return_value=None)
    def test_resend_verification_does_not_disclose_unknown_email(self, create_token):
        response = self.client.post("/api/v1/customers/resend-verification",
            json={"email":"unknown@example.test"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "accepted")

    @patch("app.main.enforce_registration_rate_limit", side_effect=HTTPException(
        status_code=429, detail="too_many_registration_attempts",
        headers={"Retry-After":"120"}))
    def test_disabled_registration_bypasses_public_registration_rate_limit(self, rate_limit):
        response = self.client.post("/api/v1/customers/register", json={
            "email":"customer@example.test", "password":"long-customer-password",
            "workspace_name":"Acme Workspace", "workspace_slug":"acme"
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "customer_self_registration_disabled")
        rate_limit.assert_not_called()

    @patch("app.main.enforce_login_rate_limit", side_effect=HTTPException(
        status_code=429, detail="too_many_authentication_attempts",
        headers={"Retry-After":"60"}))
    def test_customer_login_rate_limit_returns_retry_after(self, rate_limit):
        response = self.client.post("/api/v1/customers/token", json={
            "email":"customer@example.test", "password":"long-customer-password"
        })
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "60")

    def test_disabled_customer_registration_rejects_requests_before_payload_validation(self):
        response = self.client.post("/api/v1/customers/register", json={
            "email":"customer@example.test", "password":"short",
            "workspace_name":"Acme Workspace", "workspace_slug":"acme"
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "customer_self_registration_disabled")

    @patch("app.main.create_site")
    def test_customer_can_create_site_in_own_tenant(self, create):
        tenant_id = str(uuid4())
        create.return_value = {"id":str(uuid4()), "name":"Marketing site", "slug":"marketing",
            "plan":"shared", "status":"created"}
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        response = self.client.post("/api/v1/customer/sites",
            headers={"Authorization":"Bearer "+token},
            json={"name":"Marketing site","slug":"marketing","plan":"shared"})
        self.assertEqual(response.status_code, 201)
        create.assert_called_once_with(tenant_id, "Marketing site", "marketing", "shared")



    @patch("app.main.get_workspace")
    def test_customer_workspace_is_scoped_to_token_tenant(self, workspace):
        tenant_id = str(uuid4())
        workspace.return_value = {"id":tenant_id,"name":"Example","slug":"example"}
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id)
        response = self.client.get("/api/v1/customer/workspace",
            headers={"Authorization":"Bearer "+token})
        self.assertEqual(response.status_code, 200)
        workspace.assert_called_once_with(tenant_id)

    @patch("app.main.send_verification_email")
    @patch("app.main.create_customer")
    def test_operator_can_provision_customer_workspace(self, create, send_email):
        tenant_id = str(uuid4())
        create.return_value = {"customer_id":str(uuid4()), "email":"new@example.test",
            "tenant_id":tenant_id, "tenant_name":"New Workspace", "tenant_slug":"new-workspace",
            "hosting_plan_slug":"picho-test-shared", "role":"customer"}
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.post("/api/v1/admin/customers",
            headers={"Authorization":"Bearer "+token}, json={
                "email":"new@example.test", "password":"long-customer-password",
                "workspace_name":"New Workspace", "workspace_slug":"new-workspace",
                "hosting_plan_slug":"picho-test-shared"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "active")
        create.assert_called_once_with("new@example.test", "long-customer-password",
            "New Workspace", "new-workspace", "picho-test-shared")
        send_email.assert_not_called()

    def test_customer_cannot_provision_customer_workspace(self):
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.post("/api/v1/admin/customers",
            headers={"Authorization":"Bearer "+token}, json={
                "email":"new@example.test", "password":"long-customer-password",
                "workspace_name":"New Workspace", "workspace_slug":"new-workspace"})
        self.assertEqual(response.status_code, 403)

    def test_operator_can_suspend_customer_account(self):
        customer_id = uuid4()
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.patch(f"/api/v1/admin/customers/{customer_id}/status",
            headers={"Authorization": "Bearer " + token},
            json={"status": "suspended", "reason": "Abuse investigation"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["account_status"], "suspended")
        self.account_status.assert_called_once_with(
            str(customer_id), "suspended", "operator@example.test", "Abuse investigation"
        )

    def test_customer_cannot_change_account_status(self):
        customer_id = uuid4()
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.patch(f"/api/v1/admin/customers/{customer_id}/status",
            headers={"Authorization": "Bearer " + token},
            json={"status": "suspended", "reason": "Abuse investigation"})
        self.assertEqual(response.status_code, 403)
        self.account_status.assert_not_called()

    def test_account_status_change_requires_reason(self):
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.patch(f"/api/v1/admin/customers/{uuid4()}/status",
            headers={"Authorization": "Bearer " + token},
            json={"status": "closed", "reason": " "})
        self.assertEqual(response.status_code, 422)

    @patch("app.main.list_customers")
    @patch("app.main.list_tenants")
    @patch("app.main.list_all_sites")
    @patch("app.main.count_all_deployments")
    def test_admin_summary_is_operator_only(self, deployments, sites, tenants, customers):
        customers.return_value = [{"id":"c1"}]
        tenants.return_value = [{"id":"t1"}]
        sites.return_value = [{"id":"s1"}]
        deployments.return_value = 1
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.get("/api/v1/admin/summary",
            headers={"Authorization":"Bearer "+token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"customers":1,"tenants":1,"sites":1,"deployments":1})

    def test_customer_cannot_access_admin_collections(self):
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))
        response = self.client.get("/api/v1/admin/customers",
            headers={"Authorization":"Bearer "+token})
        self.assertEqual(response.status_code, 403)

    def test_operator_cannot_use_customer_site_endpoint(self):
        token = issue_access_token("operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        response = self.client.get("/api/v1/customer/sites",
            headers={"Authorization":"Bearer "+token})
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
