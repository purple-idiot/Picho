"""Tests for the private Caddy on-demand TLS authorization gate."""
import unittest
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
from app.main import app


class TLSAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    @patch("app.main.psycopg.connect")
    def test_authorizes_only_database_eligible_live_domain(self, connect):
        connection = MagicMock()
        connect.return_value.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = (1,)

        response = self.client.get("/internal/tls/authorize", params={"domain": "WWW.Example.COM."})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"authorized": True})
        self.assertEqual(connection.execute.call_args.args[1], ("www.example.com",))

    @patch("app.main.psycopg.connect")
    def test_denies_unverified_or_unpublished_domain(self, connect):
        connection = MagicMock()
        connect.return_value.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = None

        response = self.client.get("/internal/tls/authorize", params={"domain": "www.example.com"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "tls_domain_not_authorized")

    @patch("app.main.psycopg.connect")
    def test_rejects_invalid_domain_without_database_query(self, connect):
        response = self.client.get("/internal/tls/authorize", params={"domain": "not_a_domain"})
        self.assertEqual(response.status_code, 404)
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
