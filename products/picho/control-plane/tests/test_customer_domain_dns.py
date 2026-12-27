import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.main import app

from app import customer_domain_dns as manager
from app import cloudflare_dns


class CustomerDomainDNSManagerTests(unittest.TestCase):
    def setUp(self):
        self.connection_id = uuid4()
        self.domain = {
            "id": str(self.connection_id),
            "tenant_id": str(uuid4()),
            "hostname": "example.test",
            "connection_type": "ns",
            "provider_name": "cloudflare",
            "provider_zone_id": "zone-customer-1",
        }

    def test_txt_domains_cannot_be_managed_through_cloudflare(self):
        row = {**self.domain, "connection_type": "txt", "provider_zone_id": None}
        cursor = unittest.mock.MagicMock()
        cursor.fetchone.return_value = row
        connection = unittest.mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch.object(manager, "connect", return_value=connection), patch.object(cloudflare_dns, "list_zone_records") as list_records:
            with self.assertRaisesRegex(ValueError, "requires_ns_connection"):
                manager.list_customer_records(self.connection_id, self.domain["tenant_id"])
        list_records.assert_not_called()

    def test_out_of_zone_record_is_rejected_before_provider_call(self):
        request = manager.DNSRecordInput(type="A", name="outside.other.test", content="192.0.2.10")
        with patch.object(manager, "_domain_context", return_value=self.domain), \
             patch.object(manager, "_audit_start") as audit, \
             patch.object(cloudflare_dns, "create_zone_record") as create:
            with self.assertRaisesRegex(ValueError, "outside_domain_zone"):
                manager.create_customer_record(self.connection_id, self.domain["tenant_id"], "customer@test", request)
        audit.assert_not_called()
        create.assert_not_called()

    def test_create_uses_only_the_assigned_customer_zone(self):
        request = manager.DNSRecordInput(type="A", name="www.example.test", content="192.0.2.10")
        event_id = uuid4()
        provider_record = {"id": "record-1", "type": "A", "name": "www.example.test", "content": "192.0.2.10"}
        with patch.object(manager, "_domain_context", return_value=self.domain), \
             patch.object(manager, "_audit_start", return_value=event_id), \
             patch.object(manager, "_audit_finish") as finish, \
             patch.object(cloudflare_dns, "create_zone_record", return_value={"created": True, "record": provider_record}) as create:
            result = manager.create_customer_record(self.connection_id, self.domain["tenant_id"], "customer@test", request)
        self.assertTrue(result["created"])
        create.assert_called_once_with("zone-customer-1", request.model_dump(exclude_none=True))
        finish.assert_called_once_with(event_id, "succeeded", record=provider_record)

    def test_update_and_delete_are_scoped_to_assigned_zone(self):
        before = {"id": "record-2", "type": "A", "name": "www.example.test", "content": "192.0.2.10"}
        after = {"id": "record-2", "type": "A", "name": "www.example.test", "content": "192.0.2.11"}
        request = manager.DNSRecordInput(type="A", name="www.example.test", content="192.0.2.11")
        with patch.object(manager, "_domain_context", return_value=self.domain), \
             patch.object(manager, "_audit_start", return_value=uuid4()), \
             patch.object(manager, "_audit_finish"), \
             patch.object(manager, "_sync_managed_record"), \
             patch.object(cloudflare_dns, "get_zone_record", return_value=before) as get, \
             patch.object(cloudflare_dns, "update_zone_record", return_value=after) as update:
            result = manager.update_customer_record(self.connection_id, self.domain["tenant_id"], "customer@test", "record-2", request)
        self.assertTrue(result["updated"])
        get.assert_called_once_with("zone-customer-1", "record-2")
        update.assert_called_once_with("zone-customer-1", "record-2", request.model_dump(exclude_none=True))
        with patch.object(manager, "_domain_context", return_value=self.domain), \
             patch.object(manager, "_audit_start", return_value=uuid4()), \
             patch.object(manager, "_audit_finish"), \
             patch.object(manager, "_sync_managed_record"), \
             patch.object(cloudflare_dns, "get_zone_record", return_value=before), \
             patch.object(cloudflare_dns, "delete_zone_record") as delete:
            result = manager.delete_customer_record(self.connection_id, self.domain["tenant_id"], "customer@test", "record-2")
        self.assertTrue(result["deleted"])
        delete.assert_called_once_with("zone-customer-1", "record-2")

    def test_tenant_lookup_is_part_of_domain_query(self):
        cursor = unittest.mock.MagicMock()
        cursor.fetchone.return_value = None
        connection = unittest.mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch.object(manager, "connect", return_value=connection):
            with self.assertRaisesRegex(LookupError, "domain_connection_not_found"):
                manager._domain_context(self.connection_id, self.domain["tenant_id"])
        query, params = cursor.execute.call_args.args
        self.assertIn("tenant_id=%s", query)
        self.assertEqual(params, (str(self.connection_id), self.domain["tenant_id"]))



    def test_customer_delete_requires_explicit_confirmation(self):
        validation = patch("app.auth.validate_session")
        validation.start()
        client = TestClient(app)
        tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id,
        )
        headers = {"Authorization": "Bearer " + token}
        try:
            with patch("app.customer_domain_dns.delete_customer_record") as delete:
                url = f"/api/v1/customer/domain-connections/{uuid4()}/dns-records/record-1"
                denied = client.request("DELETE", url, headers=headers, json={"confirm": False})
                self.assertEqual(denied.status_code, 422)
                self.assertEqual(denied.json()["detail"], "dns_record_deletion_confirmation_required")
                delete.assert_not_called()
                delete.return_value = {"deleted": True, "record_id": "record-1"}
                accepted = client.request("DELETE", url, headers=headers, json={"confirm": True})
                self.assertEqual(accepted.status_code, 200)
                delete.assert_called_once()
        finally:
            client.close()
            validation.stop()


if __name__ == "__main__":
    unittest.main()
