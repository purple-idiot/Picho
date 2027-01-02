import os
import unittest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
from app.origin_server import app

class SiteSuspensionOriginTests(unittest.TestCase):
    def test_site_resolution_requires_active_site_status(self):
        from app.origin_server import resolve_site
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        with patch("app.origin_server._connect", return_value=connection):
            self.assertIsNone(resolve_site("www.example.test"))
        query = cursor.execute.call_args.args[0]
        self.assertIn("FROM picho.picho_domains d", query)
        self.assertIn("JOIN picho.picho_sites s", query)
        self.assertIn("JOIN picho.picho_site_releases r", query)
        self.assertIn("s.status='active'", query)
        self.assertIn("d.status='verified'", query)



class WwwAliasResolutionTests(unittest.TestCase):
    def test_www_hostname_falls_back_to_verified_apex_only_when_no_exact_record_exists(self):
        from app.origin_server import resolve_site
        expected = {
            "hostname": "axra.co.in",
            "tenant_id": "00000000-0000-0000-0000-000000000001",
            "site_id": "00000000-0000-0000-0000-000000000002",
            "published_release_id": "00000000-0000-0000-0000-000000000003",
        }
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = expected
        with patch("app.origin_server._connect", return_value=connection):
            self.assertEqual(resolve_site("www.axra.co.in"), expected)
        query, params = cursor.execute.call_args.args
        self.assertIn("NOT EXISTS", query)
        self.assertIn("exact.hostname=%s", query)
        self.assertEqual(params, ("www.axra.co.in", "axra.co.in", "www.axra.co.in", "www.axra.co.in"))

    def test_non_www_hostname_does_not_alias_another_domain(self):
        from app.origin_server import resolve_site
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        with patch("app.origin_server._connect", return_value=connection):
            self.assertIsNone(resolve_site("axra.co.in"))
        query, params = cursor.execute.call_args.args
        self.assertIn("NOT EXISTS", query)
        self.assertEqual(params, ("axra.co.in", "axra.co.in", "axra.co.in", "axra.co.in"))


class WebmailCertificateAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
    def tearDown(self):
        self.client.close()
    def test_webmail_hostname_is_denied_while_mail_is_disabled(self):
        with patch.dict(os.environ, {"PICHO_MAIL_SERVICE_ENABLED":"false",
                "PICHO_WEBMAIL_HOSTNAME":"webmail.example.test",
                "PICHO_WEBMAIL_URL":"https://webmail.example.test"}):
            with patch("app.origin_server.resolve_site", return_value={"hostname":"webmail.example.test"}) as resolve:
                response=self.client.get("/internal/tls/authorize",params={"domain":"webmail.example.test"})
        self.assertEqual(response.status_code,404)
        resolve.assert_not_called()
    def test_webmail_hostname_is_authorized_only_for_matching_https_url(self):
        with patch.dict(os.environ, {"PICHO_MAIL_SERVICE_ENABLED":"true",
                "PICHO_WEBMAIL_HOSTNAME":"webmail.example.test",
                "PICHO_WEBMAIL_URL":"https://webmail.example.test"}):
            with patch("app.origin_server.resolve_site") as resolve:
                response=self.client.get("/internal/tls/authorize",params={"domain":"webmail.example.test"})
        self.assertEqual(response.status_code,204)
        resolve.assert_not_called()
    def test_webmail_certificate_is_denied_for_mismatched_or_unsafe_url(self):
        base={"PICHO_MAIL_SERVICE_ENABLED":"true","PICHO_WEBMAIL_HOSTNAME":"webmail.example.test"}
        for url in ("http://webmail.example.test","https://other.example.test",
                "https://user@webmail.example.test","https://webmail.example.test/path",
                "https://webmail.example.test/?redirect=attacker"):
            with self.subTest(url=url), patch.dict(os.environ,{**base,"PICHO_WEBMAIL_URL":url}):
                response=self.client.get("/internal/tls/authorize",params={"domain":"webmail.example.test"})
                self.assertEqual(response.status_code,404)
    def test_non_webmail_domains_keep_existing_site_authorization(self):
        with patch.dict(os.environ, {"PICHO_MAIL_SERVICE_ENABLED":"true",
                "PICHO_WEBMAIL_HOSTNAME":"webmail.example.test",
                "PICHO_WEBMAIL_URL":"https://webmail.example.test"}):
            with patch("app.origin_server.resolve_site",return_value=None) as resolve:
                response=self.client.get("/internal/tls/authorize",params={"domain":"customer.example.test"})
        self.assertEqual(response.status_code,404)
        resolve.assert_called_once_with("customer.example.test")

    def test_verified_customer_mail_hostname_is_authorized_from_mail_inventory(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {"?column?": 1}
        with patch.dict(os.environ, {"PICHO_WEBMAIL_HOSTNAME":"webmail.example.test"}):
            with patch("app.origin_server._connect", return_value=connection):
                with patch("app.origin_server.resolve_site") as resolve:
                    response = self.client.get("/internal/tls/authorize",
                        params={"domain":"mail.axra.co.in"})
        self.assertEqual(response.status_code, 204)
        query, params = cursor.execute.call_args.args
        self.assertIn("FROM picho.picho_mail_domains", query)
        self.assertIn("status IN ('verified', 'active')", query)
        self.assertEqual(params, ("axra.co.in",))
        resolve.assert_not_called()

    def test_unverified_customer_mail_hostname_is_denied(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        with patch("app.origin_server._connect", return_value=connection):
            response = self.client.get("/internal/tls/authorize",
                params={"domain":"mail.axra.co.in"})
        self.assertEqual(response.status_code, 404)

    def test_mail_hostname_database_failure_is_unavailable_not_authorized(self):
        import psycopg
        with patch("app.origin_server._connect", side_effect=psycopg.OperationalError("db unavailable")):
            response = self.client.get("/internal/tls/authorize",
                params={"domain":"mail.axra.co.in"})
        self.assertEqual(response.status_code, 503)

if __name__ == "__main__":
    unittest.main()
