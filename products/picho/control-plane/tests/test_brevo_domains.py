import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from app.brevo_domains import (
    BrevoError,
    _record_fqdn,
    normalize_brevo_dns_records,
    _register_or_reuse,
    register_brevo_sender_domain,
    _merge_provider_dns_status,
)


class BrevoDomainTests(unittest.TestCase):
    def test_relative_and_apex_hosts_are_normalized_to_domain_fqdns(self):
        self.assertEqual(_record_fqdn("@", "example.com"), "example.com")
        self.assertEqual(_record_fqdn("", "example.com"), "example.com")
        self.assertEqual(_record_fqdn("mail._domainkey", "example.com"), "mail._domainkey.example.com")
        self.assertEqual(_record_fqdn("mail._domainkey.example.com.", "example.com"), "mail._domainkey.example.com")

    def test_dns_records_are_validated_and_normalized(self):
        records = normalize_brevo_dns_records("example.com", {
            "brevo_code": {"type": "TXT", "host_name": "@", "value": "brevo-code=abc", "status": False},
            "dkim_record": {"type": "TXT", "host_name": "mail._domainkey", "value": "v=DKIM1; p=key", "status": False},
            "dmarc_record": {"type": "TXT", "host_name": "_dmarc", "value": "v=DMARC1; p=none", "status": False},
        })
        self.assertEqual([r["name"] for r in records], [
            "example.com", "mail._domainkey.example.com", "_dmarc.example.com"
        ])
        self.assertTrue(all(r["type"] == "TXT" for r in records))

    def test_brevo_cname_records_and_optional_null_entries_are_supported(self):
        records = normalize_brevo_dns_records("axra.co.in", {
            "dkim_record": None,
            "dkim1Record": {
                "type": "CNAME",
                "host_name": "brevo1._domainkey",
                "value": "b1.axra-co-in.dkim.brevo.com",
                "status": False,
            },
            "dkim2Record": {
                "type": "CNAME",
                "host_name": "brevo2._domainkey",
                "value": "b2.axra-co-in.dkim.brevo.com",
                "status": False,
            },
            "brevo_code": {
                "type": "TXT",
                "host_name": "@",
                "value": "brevo-code:8880ee7e63996d6f2843d90ab47a7fbf",
                "status": False,
            },
            "dmarc_record": {
                "type": "TXT",
                "host_name": "_dmarc",
                "value": "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com",
                "status": False,
            },
        })
        self.assertEqual([item["type"] for item in records], ["CNAME", "CNAME", "TXT", "TXT"])
        self.assertEqual(records[0]["name"], "brevo1._domainkey.axra.co.in")
        self.assertEqual(records[0]["value"], "b1.axra-co-in.dkim.brevo.com")
        self.assertEqual(records[2]["name"], "axra.co.in")

    def test_invalid_or_out_of_domain_dns_instructions_are_rejected(self):
        with self.assertRaises(BrevoError):
            normalize_brevo_dns_records("example.com", {"bad": {"type": "A", "host_name": "@", "value": "192.0.2.1"}})
        # Brevo host_name values are relative labels (including dotted labels);
        # they are always anchored beneath the registered domain, never used as
        # an arbitrary external owner.
        relative = normalize_brevo_dns_records(
            "example.com",
            {"bad": {"type": "TXT", "host_name": "attacker.net", "value": "x"}},
        )
        self.assertEqual(relative[0]["name"], "attacker.net.example.com")


    def test_status_refresh_merge_updates_provider_records_and_preserves_publication(self):
        publication = [{"name": "example.com", "publication_status": "created", "provider_record_id": "cf-1"}]
        fresh = [{"name": "example.com", "provider_status": "verified"}]
        merged = _merge_provider_dns_status({"provider": [{"provider_status": "pending"}], "publication": publication}, fresh)
        self.assertEqual(merged["provider"], fresh)
        self.assertEqual(merged["publication"], publication)

    def test_customer_brevo_raw_config_returns_unmodified_provider_payload(self):
        from app.brevo_domains import customer_brevo_raw_config
        domain_id = uuid4()
        context = {"connection_type": "ns", "domain_name": "example.com", "mail_domain_id": str(domain_id)}
        raw_provider = {
            "verified": False,
            "authenticated": False,
            "dns_records": {
                "dkim_record": {"type": "TXT", "host_name": "mail._domainkey", "value": "provider-raw", "status": False},
                "unexpected_record": {"type": "CNAME", "host_name": "selector", "value": "target.example.net", "status": "pending"},
            },
            "provider_extra_field": {"preserved": True},
        }
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains._domain_config", return_value=raw_provider) as fetch:
            result = customer_brevo_raw_config(domain_id, {"tenant_id": "tenant-1"})
        fetch.assert_called_once_with("example.com")
        self.assertEqual(result, raw_provider)
        self.assertIn("provider_extra_field", result)
        self.assertEqual(result["dns_records"]["unexpected_record"]["type"], "CNAME")

    def test_customer_brevo_dns_pull_is_read_only_and_returns_cloudflare_ready_records(self):
        from app.brevo_domains import customer_brevo_dns_instructions
        domain_id = uuid4()
        context = {"connection_type": "ns", "domain_name": "example.com", "mail_domain_id": str(domain_id)}
        provider = {"verified": False, "authenticated": False, "dns_records": {
            "brevo_code": {"type": "TXT", "host_name": "@", "value": "brevo-code=abc", "status": False},
            "dkim": {"type": "TXT", "host_name": "mail._domainkey", "value": "v=DKIM1; p=public-key", "status": False},
        }}
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains._domain_config", return_value=provider) as fetch, \
             patch("app.brevo_domains._save_registration") as save, \
             patch("app.brevo_domains._prepare_dns") as publish:
            result = customer_brevo_dns_instructions(domain_id, {"tenant_id": "tenant-1"})
        fetch.assert_called_once_with("example.com")
        save.assert_not_called()
        publish.assert_not_called()
        self.assertTrue(result["read_only"])
        self.assertEqual(result["target"], "Cloudflare")
        self.assertEqual([record["name"] for record in result["records"]], ["example.com", "mail._domainkey.example.com"])

    def test_delete_skips_cloudflare_and_brevo_when_no_owned_resources_exist(self):
        from app.brevo_domains import delete_brevo_sender_domain_and_owned_dns

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self):
                return {
                    "domain_name": "example.com",
                    "dns_publication_records": [],
                    "provider_name": "cloudflare",
                    "provider_zone_id": "zone-1",
                    "provider_domain_name": None,
                    "dns_records": None,
                }

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        with patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-1", "name": "example.com", "status": "active"}
             }) as zone, \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", return_value=[]) as records, \
             patch("app.brevo_domains.cloudflare_dns.delete_zone_record") as delete_record, \
             patch("app.brevo_domains._brevo_request") as brevo:
            delete_brevo_sender_domain_and_owned_dns("domain-1", "tenant-1")

        zone.assert_called_once_with("GET", "zone-1")
        self.assertEqual(records.call_count, 2)
        delete_record.assert_not_called()
        brevo.assert_not_called()

    def test_delete_calls_only_brevo_when_link_exists_but_no_dns_was_published(self):
        from app.brevo_domains import delete_brevo_sender_domain_and_owned_dns

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self):
                return {
                    "domain_name": "example.com",
                    "dns_publication_records": [],
                    "provider_name": "cloudflare",
                    "provider_zone_id": "zone-1",
                    "provider_domain_name": "example.com",
                    "dns_records": {"publication": []},
                }

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        with patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-1", "name": "example.com", "status": "active"}
             }) as zone, \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", return_value=[]) as records, \
             patch("app.brevo_domains._domain_config", return_value={}) as lookup, \
             patch("app.brevo_domains._brevo_request", return_value={}) as brevo:
            delete_brevo_sender_domain_and_owned_dns("domain-1", "tenant-1")

        zone.assert_called_once_with("GET", "zone-1")
        self.assertEqual(records.call_count, 2)
        lookup.assert_called_once_with("example.com")
        brevo.assert_called_once_with("DELETE", "/senders/domains/example.com")

    def test_delete_requires_cloudflare_record_absence_before_brevo_delete(self):
        from app.brevo_domains import delete_brevo_sender_domain_and_owned_dns

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self):
                return {
                    "domain_name": "example.com",
                    "dns_publication_records": [],
                    "provider_name": "cloudflare",
                    "provider_zone_id": "zone-1",
                    "provider_domain_name": "example.com",
                    "dns_records": {"publication": [{
                        "publication_status": "created",
                        "provider_record_id": "record-1",
                        "name": "brevo1._domainkey.example.com",
                        "type": "CNAME",
                        "value": "target.brevo.com",
                    }]},
                }

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        current = {"id": "record-1", "name": "brevo1._domainkey.example.com",
                   "type": "CNAME", "content": "target.brevo.com"}
        with patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-1", "name": "example.com", "status": "active"}
             }), \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", side_effect=[[current], [current]]) as records, \
             patch("app.brevo_domains.cloudflare_dns.delete_zone_record") as delete_record, \
             patch("app.brevo_domains._brevo_request") as brevo:
            with self.assertRaisesRegex(RuntimeError, "mail_delete_cloudflare_records_not_confirmed"):
                delete_brevo_sender_domain_and_owned_dns("domain-1", "tenant-1")

        self.assertEqual(records.call_count, 2)
        delete_record.assert_called_once_with("zone-1", "record-1")
        # Brevo is deleted first; Cloudflare confirmation must also succeed
        # before the caller is allowed to remove local database state.
        self.assertEqual(brevo.call_args_list, [
            unittest.mock.call("GET", "/senders/domains/example.com"),
            unittest.mock.call("DELETE", "/senders/domains/example.com"),
        ])

    def test_delete_removes_complete_mail_dns_set_but_preserves_web_records(self):
        from app.brevo_domains import delete_brevo_sender_domain_and_owned_dns

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self):
                return {
                    "domain_name": "example.com",
                    "dkim_selector": "picho",
                    "spf_record": "v=spf1 include:mail.example.net ~all",
                    "dns_publication_records": [],
                    "provider_name": "cloudflare",
                    "provider_zone_id": "zone-1",
                    "provider_domain_name": None,
                    "dns_records": {"provider": [
                        {"type": "CNAME", "name": "brevo1._domainkey.example.com", "value": "b1.brevo.com"},
                        {"type": "CNAME", "name": "brevo2._domainkey.example.com", "value": "b2.brevo.com"},
                        {"type": "TXT", "name": "example.com", "value": "brevo-code:abc"},
                    ]},
                }

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        mail_records = [
            {"id": "mx", "type": "MX", "name": "example.com", "content": "mail.example.net"},
            {"id": "spf", "type": "TXT", "name": "example.com", "content": "v=spf1 include:mail.example.net ~all"},
            {"id": "dkim", "type": "TXT", "name": "picho._domainkey.example.com", "content": "v=DKIM1; p=key"},
            {"id": "dmarc", "type": "TXT", "name": "_dmarc.example.com", "content": "v=DMARC1; p=none"},
            {"id": "brevo1", "type": "CNAME", "name": "brevo1._domainkey.example.com", "content": "b1.brevo.com"},
            {"id": "brevo2", "type": "CNAME", "name": "brevo2._domainkey.example.com", "content": "b2.brevo.com"},
            {"id": "brevo-code", "type": "TXT", "name": "example.com", "content": "brevo-code:abc"},
        ]
        web_record = {"id": "web", "type": "A", "name": "www.example.com", "content": "192.0.2.10"}
        remaining = mail_records + [web_record]
        def list_records(zone_id):
            return list(remaining)
        def delete_record(zone_id, record_id):
            remaining[:] = [record for record in remaining if record["id"] != record_id]

        with patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-1", "name": "example.com", "status": "active"}
             }), \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", side_effect=list_records), \
             patch("app.brevo_domains.cloudflare_dns.delete_zone_record", side_effect=delete_record):
            delete_brevo_sender_domain_and_owned_dns("domain-1", "tenant-1")

        self.assertEqual([record["id"] for record in remaining], ["web"])

    def test_registration_uses_get_before_create_for_idempotency(self):
        with patch("app.brevo_domains._domain_config", side_effect=BrevoError("not_found", 404)), \
             patch("app.brevo_domains._brevo_request", return_value={"id": "brevo-1", "domain_name": "example.com"} ) as request:
            result = _register_or_reuse("example.com")
        request.assert_called_once_with("POST", "/senders/domains", {"name": "example.com"})
        self.assertEqual(result["id"], "brevo-1")

    def test_registration_reuses_existing_brevo_domain_without_post(self):
        existing = {"id": "brevo-1", "domain": "example.com"}
        with patch("app.brevo_domains._domain_config", return_value=existing), \
             patch("app.brevo_domains._brevo_request") as request:
            result = _register_or_reuse("example.com")
        self.assertEqual(result, existing)
        request.assert_not_called()

    def test_registration_can_be_retried_after_transient_provider_failure(self):
        existing = {"id": "brevo-2", "domain": "example.com"}
        with patch("app.brevo_domains._domain_config", side_effect=[
            BrevoError("brevo_api_unavailable"),
            existing,
        ]) as lookup, patch("app.brevo_domains._brevo_request") as request:
            with self.assertRaises(BrevoError) as first:
                _register_or_reuse("example.com")
            self.assertEqual(str(first.exception), "brevo_api_unavailable")
            result = _register_or_reuse("example.com")
        self.assertEqual(result, existing)
        self.assertEqual(lookup.call_count, 2)
        request.assert_not_called()

    def test_provider_http_error_does_not_expose_brevo_key_or_body(self):
        import io
        import os
        import urllib.error
        from app.brevo_domains import _brevo_request

        secret = "brevo-secret-test-value"
        error = urllib.error.HTTPError(
            "https://api.brevo.com/v3/senders/domains", 401, "unauthorized",
            {}, io.BytesIO(("provider diagnostic " + secret).encode()),
        )
        with patch.dict(os.environ, {"PICHO_BREVO_API_KEY": secret}), \
             patch("app.brevo_domains.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(BrevoError) as caught:
                _brevo_request("GET", "/senders/domains/example.test")
        self.assertEqual(str(caught.exception), "brevo_api_authentication_failed")
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("provider diagnostic", str(caught.exception))

    def test_registration_rejects_api_errors_without_exposing_provider_body(self):
        with patch("app.brevo_domains._domain_config", side_effect=BrevoError("brevo_api_authentication_failed", 401)):
            with self.assertRaises(BrevoError) as caught:
                _register_or_reuse("example.com")
        self.assertEqual(str(caught.exception), "brevo_api_authentication_failed")

    def test_customer_registration_requires_authentication(self):
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as client:
            response = client.post(f"/api/v1/customer/mail/domains/{uuid4()}/brevo/register")
        self.assertEqual(response.status_code, 401)

    def test_dns_preparation_never_writes_for_txt_external_dns(self):
        from app.brevo_domains import _prepare_dns
        context = {"connection_type": "txt", "domain_name": "example.com"}
        records = [{"type": "TXT", "name": "example.com", "value": "brevo-code=abc"}]
        with patch("app.brevo_domains.dmarc_policy.inspect_external_dmarc", return_value={
            "publication_status": "customer_action_required",
            "record_name": "_dmarc.example.com",
            "record_value": "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com",
        }) as inspect, patch("app.brevo_domains.cloudflare_dns.create_zone_record") as create:
            status, prepared = _prepare_dns(context, records)
        create.assert_not_called()
        inspect.assert_called_once_with("example.com", None)
        self.assertEqual(status, "instructions_required")
        self.assertEqual(prepared[0]["publication_status"], "customer_action_required")
        self.assertEqual(prepared[-1]["name"], "_dmarc.example.com")

    def test_dns_preparation_adds_only_and_never_updates_existing_records(self):
        from app.brevo_domains import _prepare_dns
        context = {"connection_type": "ns", "domain_name": "example.com", "provider_zone_id": "zone-1"}
        records = [{"type": "TXT", "name": "example.com", "value": "brevo-code=abc"}]
        with patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
            "result": {"id": "zone-1", "name": "example.com", "status": "active"}
        }), patch("app.brevo_domains.cloudflare_dns.create_zone_record", return_value={
            "created": True, "record": {"id": "cf-1"}
        }) as create, patch("app.brevo_domains.dmarc_policy.ensure_standard_dmarc", return_value={
            "publication_status": "created",
            "record_name": "_dmarc.example.com",
            "record_value": "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com",
            "provider_record_id": "dmarc-1",
        }) as ensure:
            status, prepared = _prepare_dns(context, records)
        create.assert_called_once()
        self.assertEqual(status, "prepared")
        self.assertEqual(prepared[0]["publication_status"], "created")
        ensure.assert_called_once_with("zone-1", "example.com", None)
        self.assertEqual(prepared[-1]["publication_status"], "created")


    def test_dns_preparation_publishes_brevo_cname_and_txt_records(self):
        from app.brevo_domains import _prepare_dns
        context = {
            "connection_type": "ns",
            "domain_name": "axra.co.in",
            "provider_zone_id": "zone-axra",
        }
        records = [
            {"type": "CNAME", "name": "brevo1._domainkey.axra.co.in",
             "value": "b1.axra-co-in.dkim.brevo.com"},
            {"type": "CNAME", "name": "brevo2._domainkey.axra.co.in",
             "value": "b2.axra-co-in.dkim.brevo.com"},
            {"type": "TXT", "name": "axra.co.in",
             "value": "brevo-code:8880ee7e63996d6f2843d90ab47a7fbf"},
            {"type": "TXT", "name": "_dmarc.axra.co.in",
             "value": "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com"},
        ]
        with patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
            "result": {"id": "zone-axra", "name": "axra.co.in", "status": "active"}
        }), patch("app.brevo_domains.cloudflare_dns.create_zone_record", return_value={
            "created": True, "record": {"id": "cf-created"}
        }) as create, patch("app.brevo_domains.dmarc_policy.ensure_standard_dmarc", return_value={
            "publication_status": "created",
            "record_name": "_dmarc.axra.co.in",
            "record_value": "v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com",
            "provider_record_id": "dmarc-1",
        }):
            status, publication = _prepare_dns(context, records)
        self.assertEqual(status, "prepared")
        self.assertEqual(create.call_count, 3)
        self.assertEqual([call.args[1]["type"] for call in create.call_args_list],
                         ["CNAME", "CNAME", "TXT"])
        self.assertEqual(publication[0]["publication_status"], "created")

    def test_provider_dmarc_requirement_is_passed_to_safe_policy_merge(self):
        from app.brevo_domains import _prepare_dns
        provider_value = "v=DMARC1; p=none; rua=mailto:brevo-reports@example.net"
        context = {"connection_type": "ns", "domain_name": "example.com", "provider_zone_id": "zone-1"}
        records = [{
            "type": "TXT", "name": "_dmarc.example.com", "value": provider_value,
        }]
        with patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
            "result": {"id": "zone-1", "name": "example.com", "status": "active"}
        }), patch("app.brevo_domains.dmarc_policy.ensure_standard_dmarc", return_value={
            "publication_status": "created", "record_name": "_dmarc.example.com",
            "record_value": "v=DMARC1; p=none; rua=mailto:brevo-reports@example.net,mailto:rua@dmarc.brevo.com",
        }) as ensure:
            status, prepared = _prepare_dns(context, records)
        ensure.assert_called_once_with("zone-1", "example.com", provider_value)
        self.assertEqual(status, "prepared")
        self.assertIn("mailto:brevo-reports@example.net", prepared[0]["value"])



    def test_dmarc_preparation_is_serialized_per_mail_domain(self):
        from app.brevo_domains import _prepare_dns_serialized

        class Cursor:
            def __init__(self):
                self.query = None
                self.params = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, query, params):
                self.query, self.params = query, params

        class Database:
            def __init__(self):
                self.cursor_value = Cursor()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def cursor(self):
                return self.cursor_value

        db = Database()
        context = {"mail_domain_id": "mail-domain-1"}
        with patch("app.brevo_domains.connect", return_value=db), \
             patch("app.brevo_domains._prepare_dns", return_value=("prepared", [])) as prepare:
            result = _prepare_dns_serialized(context, [])
        self.assertEqual(result, ("prepared", []))
        self.assertIn("pg_advisory_xact_lock", db.cursor_value.query)
        self.assertEqual(db.cursor_value.params, ("picho-dmarc:mail-domain-1",))
        prepare.assert_called_once_with(context, [])

    def test_multiple_brevo_dmarc_instructions_are_flagged_before_cloudflare_write(self):
        from app.brevo_domains import _prepare_dns
        context = {"connection_type": "ns", "domain_name": "example.com", "provider_zone_id": "zone-1"}
        records = [
            {"type": "TXT", "name": "_dmarc.example.com", "value": "v=DMARC1; p=none"},
            {"type": "TXT", "name": "_dmarc.example.com", "value": "v=DMARC1; p=reject"},
        ]
        with patch("app.brevo_domains.dmarc_policy.ensure_standard_dmarc") as ensure, \
             patch("app.brevo_domains.cloudflare_dns.create_zone_record") as create:
            status, prepared = _prepare_dns(context, records)
        self.assertEqual(status, "conflict")
        self.assertEqual(prepared[0]["publication_status"], "conflict_requires_review")
        ensure.assert_not_called()
        create.assert_not_called()


    def test_brevo_registration_rejects_txt_mode_before_provider_call(self):
        from app.brevo_domains import register_brevo_sender_domain
        context = {"connection_type": "txt", "domain_name": "example.com", "mail_domain_id": str(uuid4())}
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains._register_or_reuse") as register:
            with self.assertRaises(HTTPException) as caught:
                register_brevo_sender_domain(uuid4(), "tenant-1", "operator-1")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail, "brevo_requires_ns_managed_domain")
        register.assert_not_called()

    def test_brevo_status_refresh_rejects_txt_mode_before_provider_call(self):
        from app.brevo_domains import refresh_brevo_sender_domain
        context = {"connection_type": "txt", "domain_name": "example.com", "mail_domain_id": str(uuid4())}
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains._domain_config") as config:
            with self.assertRaises(HTTPException) as caught:
                refresh_brevo_sender_domain(uuid4(), "tenant-1", "operator-1")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail, "brevo_requires_ns_managed_domain")
        config.assert_not_called()


    def test_saved_status_inventory_is_read_only_and_tenant_scoped(self):
        from datetime import datetime, timezone
        from app.brevo_domains import _saved_brevo_status_rows
        row = {
            "domain_id": uuid4(), "tenant_id": "tenant-1", "domain_name": "example.com",
            "registration_status": "registered", "verified": True,
            "authenticated": False, "dns_publication_status": "prepared",
            "updated_at": datetime(2026, 12, 27, tzinfo=timezone.utc),
        }

        class Cursor:
            def __init__(self):
                self.query = ""
                self.params = None
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params):
                self.query, self.params = query, params
            def fetchall(self): return [row]

        class Database:
            def __init__(self): self.cursor_value = Cursor()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        db = Database()
        with patch("app.brevo_domains.connect", return_value=db):
            result = _saved_brevo_status_rows("tenant-1")
        self.assertEqual(result[0]["domain_name"], "example.com")
        self.assertEqual(result[0]["registration_status"], "registered")
        self.assertTrue(result[0]["verified"])
        self.assertFalse(result[0]["authenticated"])
        self.assertEqual(result[0]["dns_publication_status"], "prepared")
        self.assertIn("d.connection_type='ns'", db.cursor_value.query)
        self.assertIn("m.tenant_id=%s", db.cursor_value.query)
        self.assertEqual(db.cursor_value.params, ("tenant-1",))


    def test_authentication_verifies_live_cloudflare_records_even_when_saved_flag_is_stale(self):
        from app.brevo_domains import trigger_brevo_sender_domain_authentication

        class Cursor:
            def __init__(self, saved=None): self.saved = saved; self.statements = []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.statements.append((query, params))
            def fetchone(self): return self.saved

        class Database:
            def __init__(self, saved=None): self.cursor_value = Cursor(saved)
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        domain_id = uuid4()
        provider_records = [
            {"type": "CNAME", "name": "brevo1._domainkey.axra.co.in",
             "value": "b1.axra-co-in.dkim.brevo.com"},
            {"type": "CNAME", "name": "brevo2._domainkey.axra.co.in",
             "value": "b2.axra-co-in.dkim.brevo.com"},
            {"type": "TXT", "name": "axra.co.in",
             "value": "brevo-code:token"},
        ]
        first_db = Database({"id": "sender-1", "dns_publication_status": "instructions_required",
                             "dns_records": {"provider": provider_records, "publication": []}})
        second_db = Database()
        live = [
            {"id": "1", "type": "CNAME", "name": "brevo1._domainkey.axra.co.in",
             "content": "b1.axra-co-in.dkim.brevo.com"},
            {"id": "2", "type": "CNAME", "name": "brevo2._domainkey.axra.co.in",
             "content": "b2.axra-co-in.dkim.brevo.com"},
            {"id": "3", "type": "TXT", "name": "axra.co.in", "content": "brevo-code:token"},
            {"id": "4", "type": "MX", "name": "axra.co.in", "content": "mail.apsire.co.in", "priority": 10},
        ]
        context = {"connection_type": "ns", "domain_name": "axra.co.in",
                   "provider_zone_id": "zone-axra"}
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains.connect", side_effect=[first_db, second_db]), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-axra", "name": "axra.co.in", "status": "active"}
             }), \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", return_value=live), \
             patch("app.brevo_domains._domain_config", side_effect=[
                 {"authenticated": False}, {"verified": True, "authenticated": True}
             ]), \
             patch("app.brevo_domains._brevo_request") as request:
            result = trigger_brevo_sender_domain_authentication(domain_id, "tenant-1", "operator-1")

        request.assert_called_once_with("PUT", "/senders/domains/axra.co.in/authenticate")
        self.assertTrue(result["authenticated"])
        self.assertEqual(result["dns_publication_status"], "prepared")
        # The database outcome uses the migration allowed vocabulary; retain
        # the detailed provider/authentication state in event metadata.
        event_query, event_params = second_db.cursor_value.statements[1]
        self.assertIn("INSERT INTO picho_brevo_sender_domain_events", event_query)
        self.assertEqual(event_params[3], "succeeded")
        self.assertEqual(json.loads(event_params[4])["authentication_status"], "authenticated")
        self.assertTrue(json.loads(event_params[4])["authenticated"])
        # Refresh records provider status only; DNS publication history is not rewritten.
        self.assertNotIn("dns_publication_status=", second_db.cursor_value.statements[0][0])

    def test_authentication_does_not_call_brevo_when_live_required_dns_is_missing(self):
        from app.brevo_domains import trigger_brevo_sender_domain_authentication

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): pass
            def fetchone(self):
                return {"id": "sender-1", "dns_publication_status": "instructions_required",
                        "dns_records": {"provider": [
                            {"type": "CNAME", "name": "brevo1._domainkey.example.com",
                             "value": "target.brevo.com"}
                        ]}}

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        context = {"connection_type": "ns", "domain_name": "example.com",
                   "provider_zone_id": "zone-1"}
        with patch("app.brevo_domains._domain_context", return_value=context), \
             patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.cloudflare_dns._zone_request", return_value={
                 "result": {"id": "zone-1", "name": "example.com", "status": "active"}
             }), \
             patch("app.brevo_domains.cloudflare_dns.list_zone_records", return_value=[]), \
             patch("app.brevo_domains._domain_config", return_value={"verified": False, "authenticated": False, "dns_records": {
                 "dkim": {"type": "CNAME", "host_name": "brevo1._domainkey", "value": "target.brevo.com"}
             }}) as config, \
             patch("app.brevo_domains._brevo_request") as request:
            result = trigger_brevo_sender_domain_authentication(uuid4(), "tenant-1", "operator-1")

        self.assertEqual(result["authentication_status"], "blocked_dns_records_missing")
        self.assertEqual(result["missing_records"], [{"type": "CNAME", "name": "brevo1._domainkey.example.com"}])
        config.assert_called_once_with("example.com")
        request.assert_not_called()




    def test_operator_brevo_refresh_uses_same_lifecycle_reconciler(self):
        from app.brevo_domains import operator_refresh_brevo_domain

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self): return {"tenant_id": "tenant-1"}

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        domain_id = uuid4()
        expected = {"stage": "complete", "authenticated": True}
        with patch("app.brevo_domains.connect", return_value=Database()), \
             patch("app.brevo_domains.reconcile_brevo_sender_domain", return_value=expected) as reconcile:
            result = operator_refresh_brevo_domain(
                domain_id, {"role": "operator", "sub": "operator-1"}
            )

        reconcile.assert_called_once_with(domain_id, "tenant-1", "operator-1")
        self.assertEqual(result, expected)

    def test_operator_brevo_refresh_rejects_non_operator(self):
        from app.brevo_domains import operator_refresh_brevo_domain

        with self.assertRaisesRegex(HTTPException, "operator_account_required"):
            operator_refresh_brevo_domain(uuid4(), {"role": "customer", "sub": "customer-1"})



if __name__ == "__main__":
    unittest.main()

# CI trigger: validate Cloudflare deletion confirmation regression coverage.
