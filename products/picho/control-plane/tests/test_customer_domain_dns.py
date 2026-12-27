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


    def test_hostname_and_target_values_are_validated(self):
        invalid_records = [
            manager.DNSRecordInput(type="A", name="bad..example.test", content="192.0.2.10"),
            manager.DNSRecordInput(type="CNAME", name="www.example.test", content="bad..target.test"),
            manager.DNSRecordInput(type="MX", name="example.test", content="192.0.2.1", priority=10),
            manager.DNSRecordInput(
                type="SRV", name="_sip._tcp.example.test",
                data={"service": "_sip", "proto": "_tcp", "name": "example.test",
                      "priority": 10, "weight": 5, "port": 5060, "target": "sip..example.test"},
            ),
        ]
        for request in invalid_records:
            with self.subTest(record=request.type, name=request.name):
                with self.assertRaises(ValueError):
                    manager._validated_record(request, self.domain["hostname"])

    def test_srv_and_underscore_txt_names_are_accepted(self):
        srv = manager.DNSRecordInput(
            type="SRV", name="_sip._tcp.example.test",
            data={"service": "_sip", "proto": "_tcp", "name": "example.test",
                  "priority": 10, "weight": 5, "port": 5060, "target": "sip.example.test"},
        )
        txt = manager.DNSRecordInput(
            type="TXT", name="_dmarc.example.test", content="v=DMARC1; p=none",
        )
        self.assertEqual(manager._validated_record(srv, self.domain["hostname"])["data"]["target"],
                         "sip.example.test")
        self.assertEqual(manager._validated_record(txt, self.domain["hostname"])["name"],
                         "_dmarc.example.test")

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



    def test_customer_cannot_access_another_tenants_dns_connection(self):
        validation = patch("app.auth.validate_session")
        validation.start()
        client = TestClient(app)
        tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=tenant_id,
        )
        headers = {"Authorization": "Bearer " + token}
        foreign_connection_id = uuid4()
        try:
            with patch("app.customer_domain_dns.list_customer_records", side_effect=LookupError("domain_connection_not_found")) as records:
                response = client.get(
                    f"/api/v1/customer/domain-connections/{foreign_connection_id}/dns-records",
                    headers=headers,
                )
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["detail"], "domain_connection_not_found")
            records.assert_called_once_with(foreign_connection_id, tenant_id)
        finally:
            client.close()
            validation.stop()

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


    def test_operator_dns_audit_is_domain_scoped_and_includes_tenant_context(self):
        event = {
            "id": str(uuid4()), "tenant_id": self.domain["tenant_id"],
            "tenant_name": "Customer A", "hostname": "example.test",
            "action": "update", "outcome": "failed",
            "error_code": "cloudflare_rate_limited",
        }
        cursor = unittest.mock.MagicMock()
        cursor.fetchone.return_value = {"id": str(self.connection_id)}
        cursor.fetchall.return_value = [event]
        connection = unittest.mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch.object(manager, "connect", return_value=connection):
            result = manager.list_operator_dns_audit(self.connection_id, 50)
        self.assertEqual(result, [event])
        self.assertEqual(cursor.execute.call_args_list[0].args[1], (str(self.connection_id),))
        self.assertEqual(cursor.execute.call_args_list[1].args[1], (str(self.connection_id), 50))
        self.assertIn("picho_domain_dns_audit", cursor.execute.call_args_list[1].args[0])
        self.assertIn("picho_tenants", cursor.execute.call_args_list[1].args[0])

    def test_operator_dns_audit_route_is_operator_only(self):
        validation = patch("app.auth.validate_session")
        validation.start()
        client = TestClient(app)
        connection_id = uuid4()
        operator_token = issue_access_token(
            "operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes",
        )
        customer_token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()),
        )
        try:
            with patch("app.customer_domain_dns.list_operator_dns_audit", return_value=[]) as audit:
                operator_response = client.get(
                    f"/api/v1/admin/domain-connections/{connection_id}/dns-audit",
                    headers={"Authorization": "Bearer " + operator_token},
                )
                self.assertEqual(operator_response.status_code, 200)
                audit.assert_called_once_with(connection_id, 100)
                customer_response = client.get(
                    f"/api/v1/admin/domain-connections/{connection_id}/dns-audit",
                    headers={"Authorization": "Bearer " + customer_token},
                )
                self.assertEqual(customer_response.status_code, 403)
                self.assertEqual(client.get(
                    f"/api/v1/admin/domain-connections/{connection_id}/dns-audit?limit=201",
                    headers={"Authorization": "Bearer " + operator_token},
                ).status_code, 422)
        finally:
            client.close()
            validation.stop()

    def test_dns_management_is_blocked_until_nameserver_delegation_is_active(self):
        row = {**self.domain, "status": "awaiting_nameserver_delegation"}
        cursor = unittest.mock.MagicMock()
        cursor.fetchone.return_value = row
        connection = unittest.mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch.object(manager, "connect", return_value=connection), \
             patch.object(cloudflare_dns, "list_zone_records") as list_records:
            with self.assertRaisesRegex(ValueError, "nameserver_delegation_not_verified"):
                manager.list_customer_records(self.connection_id, self.domain["tenant_id"])
        list_records.assert_not_called()


if __name__ == "__main__":
    unittest.main()

