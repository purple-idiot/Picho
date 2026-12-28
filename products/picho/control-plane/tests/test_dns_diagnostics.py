import os
import unittest
from unittest.mock import MagicMock, patch
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.dns_diagnostics import (
    compare_dns_values,
    evaluate_website_route,
    evaluate_delegation,
    overall_dns_status,
    _lookup_soa_zone,
)
from app.main import app

SECRET = "test-only-secret-with-at-least-32-bytes"


class DomainDnsDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": SECRET,
            "PICHO_BOOTSTRAP_EMAIL": "operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD": "test-only-password",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        customer_token = issue_access_token(
            "customer@example.test", "customer", SECRET, tenant_id=self.tenant_id
        )
        operator_token = issue_access_token("operator@example.test", "operator", SECRET)
        self.customer_headers = {"Authorization": "Bearer " + customer_token}
        self.operator_headers = {"Authorization": "Bearer " + operator_token}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_record_comparison_distinguishes_present_missing_conflict_and_unavailable(self):
        self.assertEqual(compare_dns_values(["1.2.3.4"], ["1.2.3.4"]), "present")
        self.assertEqual(compare_dns_values(["1.2.3.4"], []), "missing")
        self.assertEqual(compare_dns_values(["1.2.3.4"], ["1.2.3.5"]), "conflict")
        self.assertEqual(compare_dns_values(["1.2.3.4"], None), "unavailable")
        self.assertEqual(compare_dns_values(None, []), "not_configured")
        self.assertEqual(compare_dns_values(["AbC"], ["abc"], "TXT"), "conflict")
        self.assertEqual(compare_dns_values(["AbC"], ["AbC"], "TXT"), "present")

    def test_website_route_accepts_exact_cname(self):
        self.assertEqual(
            evaluate_website_route(
                "hosting.example.net", ["hosting.example.net"], ["192.0.2.10"], ["2001:db8::10"],
                ["192.0.2.10"], ["2001:db8::10"],
            ),
            "present",
        )

    def test_website_route_accepts_apex_flattening_to_ingress_addresses(self):
        self.assertEqual(
            evaluate_website_route(
                "hosting.example.net", [], ["192.0.2.10"], [],
                ["192.0.2.10"], ["2001:db8::10"],
            ),
            "present",
        )

    def test_website_route_detects_missing_and_conflicting_records(self):
        self.assertEqual(
            evaluate_website_route("hosting.example.net", [], [], [], ["192.0.2.10"], []),
            "missing",
        )
        self.assertEqual(
            evaluate_website_route(
                "hosting.example.net", ["other.example.net"], [], [],
                ["192.0.2.10"], [],
            ),
            "conflict",
        )
        self.assertEqual(
            evaluate_website_route("hosting.example.net", None, [], [], ["192.0.2.10"], []),
            "unavailable",
        )

    def test_delegation_checks_compare_assigned_nameservers_for_ns_mode(self):
        self.assertEqual(
            evaluate_delegation(
                "ns", ["ns1.example.net", "ns2.example.net"],
                ["ns1.example.net", "ns2.example.net"], True,
            ),
            "present",
        )
        self.assertEqual(
            evaluate_delegation("ns", ["ns1.example.net"], ["ns2.example.net"], True),
            "conflict",
        )
        self.assertEqual(
            evaluate_delegation("txt", [], ["ns1.external.example"], True),
            "present",
        )
        self.assertEqual(
            evaluate_delegation("txt", [], ["ns1.external.example"], False),
            "missing",
        )
        self.assertEqual(evaluate_delegation("txt", [], [], False), "missing")

    def test_overall_status_prioritizes_conflict_then_unavailable_then_missing(self):
        self.assertEqual(overall_dns_status([{"status": "present"}, {"status": "missing"}]), "degraded")
        self.assertEqual(overall_dns_status([{"status": "unavailable"}, {"status": "missing"}]), "unavailable")
        self.assertEqual(overall_dns_status([{"status": "conflict"}, {"status": "unavailable"}]), "conflict")
        self.assertEqual(overall_dns_status([{"status": "present"}, {"status": "not_configured"}]), "incomplete")

    def test_customer_diagnostics_require_customer_identity(self):
        connection_id = uuid4()
        response = self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-diagnostics"
        )
        self.assertEqual(response.status_code, 401)

    def test_operator_diagnostics_require_operator_identity(self):
        connection_id = uuid4()
        response = self.client.get(
            f"/api/v1/admin/domain-connections/{connection_id}/dns-diagnostics",
            headers=self.customer_headers,
        )
        self.assertEqual(response.status_code, 403)

    @patch("app.dns_diagnostics.diagnose_domain_connection")
    def test_customer_diagnostics_are_tenant_scoped(self, diagnose):
        connection_id = uuid4()
        diagnose.return_value = {
            "domain": "example.test", "status": "healthy", "checked_at": "2026-12-27T00:00:00Z",
            "checks": [],
        }
        response = self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-diagnostics",
            headers=self.customer_headers,
        )
        self.assertEqual(response.status_code, 200)
        diagnose.assert_called_once_with(connection_id, self.tenant_id)

    @patch("app.dns_diagnostics.diagnose_domain_connection")
    def test_operator_can_run_diagnostics(self, diagnose):
        connection_id = uuid4()
        diagnose.return_value = {
            "domain": "example.test", "status": "healthy", "checked_at": "2026-12-27T00:00:00Z",
            "checks": [],
        }
        response = self.client.get(
            f"/api/v1/admin/domain-connections/{connection_id}/dns-diagnostics",
            headers=self.operator_headers,
        )
        self.assertEqual(response.status_code, 200)
        diagnose.assert_called_once_with(connection_id)


    def test_external_subdomain_uses_its_enclosing_soa_zone(self):
        rrset = MagicMock()
        rrset.name = "example.co.in."
        answer = MagicMock()
        answer.rrset = rrset
        resolver = MagicMock()
        resolver.resolve.return_value = answer
        with patch("app.dns_diagnostics.dns.resolver.Resolver", return_value=resolver):
            self.assertEqual(_lookup_soa_zone("www.example.co.in"), "example.co.in")
        resolver.resolve.assert_called_once_with("www.example.co.in", "SOA")


if __name__ == "__main__":
    unittest.main()
