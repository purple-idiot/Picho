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
