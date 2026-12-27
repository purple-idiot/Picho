import unittest
from unittest.mock import patch

from app.dmarc_policy import (
    DEFAULT_DMARC_POLICY,
    DmarcPolicyError,
    ensure_standard_dmarc,
    inspect_external_dmarc,
    merge_reporting_addresses,
)


class DmarcPolicyTests(unittest.TestCase):
    def test_default_policy_is_exact_when_no_record_exists(self):
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[]), \
             patch("app.dmarc_policy.cloudflare_dns.create_zone_record", return_value={
                 "created": True,
                 "record": {"id": "dmarc-1", "content": DEFAULT_DMARC_POLICY},
             }) as create:
            result = ensure_standard_dmarc("zone-1", "example.com")
        self.assertEqual(result["publication_status"], "created")
        self.assertEqual(result["record_value"], DEFAULT_DMARC_POLICY)
        self.assertEqual(create.call_args.args[1]["content"], DEFAULT_DMARC_POLICY)

    def test_brevo_reporting_address_is_used_without_dropping_default(self):
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[]), \
             patch("app.dmarc_policy.cloudflare_dns.create_zone_record", return_value={
                 "created": True,
                 "record": {"id": "dmarc-1", "content": "v=DMARC1; p=none; rua=mailto:brevo-extra@example.net,mailto:rua@dmarc.brevo.com"},
             }) as create:
            ensure_standard_dmarc(
                "zone-1", "example.com",
                "v=DMARC1; p=none; rua=mailto:brevo-extra@example.net",
            )
        value = create.call_args.args[1]["content"]
        self.assertIn("mailto:brevo-extra@example.net", value)
        self.assertIn("mailto:rua@dmarc.brevo.com", value)

    def test_existing_policy_tags_and_reporting_destinations_are_preserved(self):
        existing_value = (
            "v=DMARC1; p=reject; sp=quarantine; pct=25; "
            "rua=mailto:reports@example.org; ruf=mailto:forensics@example.org; fo=1"
        )
        expected = (
            "v=DMARC1; p=reject; sp=quarantine; pct=25; "
            "rua=mailto:reports@example.org,mailto:rua@dmarc.brevo.com; "
            "ruf=mailto:forensics@example.org; fo=1"
        )
        merged = merge_reporting_addresses(existing_value, ["mailto:rua@dmarc.brevo.com"])
        self.assertEqual(merged, expected)

    def test_existing_reporting_destination_is_not_duplicated(self):
        existing_value = "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com"
        self.assertEqual(
            merge_reporting_addresses(existing_value, ["mailto:rua@dmarc.brevo.com"]),
            existing_value,
        )

    def test_existing_valid_record_is_updated_only_for_reporting_address(self):
        existing = {
            "id": "dmarc-existing",
            "type": "TXT",
            "name": "_dmarc.example.com",
            "content": "v=DMARC1; p=reject; adkim=s; rua=mailto:reports@example.org",
        }
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[existing]), \
             patch("app.dmarc_policy.cloudflare_dns.update_zone_txt_record", return_value={
                 **existing,
                 "content": "v=DMARC1; p=reject; adkim=s; rua=mailto:reports@example.org,mailto:rua@dmarc.brevo.com",
             }) as update:
            result = ensure_standard_dmarc("zone-1", "example.com")
        self.assertEqual(result["publication_status"], "updated_reporting")
        self.assertEqual(update.call_args.kwargs["expected_content"], existing["content"])
        self.assertIn("p=reject", update.call_args.kwargs["content"])

    def test_malformed_record_is_flagged_without_update(self):
        existing = {"id": "dmarc-1", "type": "TXT", "name": "_dmarc.example.com", "content": "v=DMARC1; p=none; p=reject"}
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[existing]), \
             patch("app.dmarc_policy.cloudflare_dns.update_zone_txt_record") as update:
            with self.assertRaisesRegex(DmarcPolicyError, "malformed"):
                ensure_standard_dmarc("zone-1", "example.com")
        update.assert_not_called()

    def test_multiple_dmarc_records_are_flagged_without_mutation(self):
        records = [
            {"id": "dmarc-1", "type": "TXT", "name": "_dmarc.example.com", "content": "v=DMARC1; p=none"},
            {"id": "dmarc-2", "type": "TXT", "name": "_dmarc.example.com", "content": "v=DMARC1; p=reject"},
        ]
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=records), \
             patch("app.dmarc_policy.cloudflare_dns.create_zone_record") as create, \
             patch("app.dmarc_policy.cloudflare_dns.update_zone_txt_record") as update:
            with self.assertRaisesRegex(DmarcPolicyError, "multiple_or_conflicting"):
                ensure_standard_dmarc("zone-1", "example.com")
        create.assert_not_called()
        update.assert_not_called()

    def test_non_txt_record_at_dmarc_owner_is_flagged(self):
        record = {"id": "cname-1", "type": "CNAME", "name": "_dmarc.example.com", "content": "other.example.net"}
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[record]):
            with self.assertRaisesRegex(DmarcPolicyError, "non_txt_record_conflict"):
                ensure_standard_dmarc("zone-1", "example.com")

    def test_invalid_brevo_dmarc_instruction_is_flagged(self):
        with patch("app.dmarc_policy.cloudflare_dns.list_zone_records", return_value=[]), \
             patch("app.dmarc_policy.cloudflare_dns.create_zone_record") as create:
            with self.assertRaisesRegex(DmarcPolicyError, "malformed"):
                ensure_standard_dmarc("zone-1", "example.com", "v=DMARC1; p=maybe")
        create.assert_not_called()


    def test_external_dns_missing_record_returns_customer_instruction_only(self):
        class MissingResolver:
            timeout = None
            lifetime = None

            def resolve(self, name, record_type):
                import dns.resolver
                raise dns.resolver.NoAnswer

        with patch("app.dmarc_policy.dns.resolver.Resolver", return_value=MissingResolver()):
            result = inspect_external_dmarc("example.com")
        self.assertEqual(result["publication_status"], "customer_action_required")
        self.assertEqual(result["record_value"], DEFAULT_DMARC_POLICY)

    def test_external_dns_existing_policy_is_merged_without_write(self):
        class Answer:
            strings = [b"v=DMARC1; p=reject; rua=mailto:reports@example.org"]

        class MissingResolver:
            timeout = None
            lifetime = None

            def resolve(self, name, record_type):
                return [Answer()]

        with patch("app.dmarc_policy.dns.resolver.Resolver", return_value=MissingResolver()):
            result = inspect_external_dmarc("example.com")
        self.assertEqual(result["publication_status"], "customer_action_required")
        self.assertIn("p=reject", result["record_value"])
        self.assertIn("mailto:reports@example.org", result["record_value"])
        self.assertIn("mailto:rua@dmarc.brevo.com", result["record_value"])

    def test_external_dns_multiple_records_are_flagged(self):
        class Answer:
            def __init__(self, value):
                self.strings = [value]

        class MissingResolver:
            timeout = None
            lifetime = None

            def resolve(self, name, record_type):
                return [Answer(b"v=DMARC1; p=none"), Answer(b"v=DMARC1; p=reject")]

        with patch("app.dmarc_policy.dns.resolver.Resolver", return_value=MissingResolver()):
            with self.assertRaisesRegex(DmarcPolicyError, "multiple_or_conflicting"):
                inspect_external_dmarc("example.com")



if __name__ == "__main__":
    unittest.main()
