"""Smoke tests for the bundled Picho customer/admin console."""
import unittest

from fastapi.testclient import TestClient

from app.main import app


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_root_serves_console_shell(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Picho Console", response.text)
        self.assertIn("./app.js", response.text)

    def test_static_assets_are_served(self):
        for asset in ("styles.css", "app.js", "picho-api.js", "picho-mail.js", "picho-domain-console.js"):
            with self.subTest(asset=asset):
                response = self.client.get(f"/{asset}")
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.text)


if __name__ == "__main__":
    unittest.main()
