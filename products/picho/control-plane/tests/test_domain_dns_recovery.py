import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.main import app
from app import domain_dns_recovery as recovery


class CustomerDNSRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.snapshot_id = uuid4()
        self.row = {
            "id": self.snapshot_id,
            "provider_record_id": "original-record",
            "active_provider_record_id": "active-record",
            "record_type": "A",
            "record_name": "www.example.test",
            "record_content": "192.0.2.10",
            "record_data": None,
            "ttl": 1,
            "proxied": False,
            "priority": None,
        }
        self.domain = {
            "id": str(uuid4()), "tenant_id": str(uuid4()), "hostname": "example.test",
            "connection_type": "ns", "provider_name": "cloudflare", "provider_zone_id": "zone-1",
        }

    def test_classifies_unchanged_modified_missing_and_conflict(self):
        expected = recovery._snapshot_record(self.row)
        unchanged = {"id": "active-record", **expected}
        modified = {**unchanged, "content": "192.0.2.20"}
        conflict = {"id": "customer-record", **expected}
        self.assertEqual(recovery._classify(self.row, [unchanged])[0], "unchanged")
        self.assertEqual(recovery._classify(self.row, [modified])[0], "modified")
        self.assertEqual(recovery._classify(self.row, [])[0], "missing")
        self.assertEqual(recovery._classify(self.row, [conflict])[0], "conflict")

    def test_restore_refuses_conflict_before_any_provider_write(self):
        conflict = {"id": "customer-record", **recovery._snapshot_record(self.row)}
        with patch.object(recovery, "_domain_context", return_value=self.domain), \
             patch.object(recovery, "_snapshot_rows", return_value=[self.row]), \
             patch.object(recovery.cloudflare_dns, "list_zone_records", return_value=[conflict]), \
             patch.object(recovery.cloudflare_dns, "update_zone_record") as update, \
             patch.object(recovery.cloudflare_dns, "create_zone_record") as create:
            with self.assertRaisesRegex(ValueError, "conflict_requires_manual_review"):
                recovery.restore_customer_dns_defaults(
                    uuid4(), self.domain["tenant_id"], "customer@example.test", [self.snapshot_id]
                )
        update.assert_not_called()
        create.assert_not_called()

    def test_restore_requires_explicit_confirmation(self):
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
            with patch("app.domain_dns_recovery.restore_customer_dns_defaults") as restore:
                response = client.post(
                    f"/api/v1/customer/domain-connections/{uuid4()}/dns-defaults/restore",
                    headers=headers,
                    json={"confirm": False, "snapshot_ids": [str(self.snapshot_id)]},
                )
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"], "dns_default_restore_confirmation_required")
                restore.assert_not_called()
        finally:
            client.close()
            validation.stop()

    def test_restore_rejects_snapshot_outside_tenant_scope_before_provider_read(self):
        foreign_snapshot_id = uuid4()
        with patch.object(recovery, "_domain_context", return_value=self.domain), \
             patch.object(recovery, "_snapshot_rows", return_value=[]) as snapshots, \
             patch.object(recovery.cloudflare_dns, "list_zone_records") as list_records:
            with self.assertRaisesRegex(ValueError, "dns_default_snapshot_not_found"):
                recovery.restore_customer_dns_defaults(
                    uuid4(), self.domain["tenant_id"], "customer@example.test", [foreign_snapshot_id]
                )
        snapshots.assert_called_once()
        list_records.assert_not_called()

    def test_modified_record_restore_records_successful_audit_lifecycle(self):
        current = {"id": "active-record", **recovery._snapshot_record(self.row), "content": "192.0.2.20"}
        restored = {"id": "active-record", **recovery._snapshot_record(self.row)}
        event_id = uuid4()
        with patch.object(recovery, "_domain_context", return_value=self.domain), \
             patch.object(recovery, "_snapshot_rows", return_value=[self.row]), \
             patch.object(recovery.cloudflare_dns, "list_zone_records", return_value=[current]), \
             patch.object(recovery.cloudflare_dns, "update_zone_record", return_value=restored) as update, \
             patch.object(recovery, "_audit_start", return_value=event_id) as audit_start, \
             patch.object(recovery, "_audit_finish") as audit_finish, \
             patch.object(recovery, "_sync_managed") as sync:
            result = recovery.restore_customer_dns_defaults(
                uuid4(), self.domain["tenant_id"], "customer@example.test", [self.snapshot_id]
            )
        self.assertEqual(result["restored"], 1)
        audit_start.assert_called_once_with(
            self.domain, self.snapshot_id, "customer@example.test", "active-record", current
        )
        audit_finish.assert_called_once_with(event_id, "succeeded", restored)
        update.assert_called_once()
        sync.assert_called_once_with(self.domain, "active-record", restored)

    def test_missing_record_restore_recreates_record_and_repoints_snapshot(self):
        restored = {"id": "replacement-record", **recovery._snapshot_record(self.row)}
        event_id = uuid4()
        db = MagicMock()
        db.__enter__.return_value = db
        with patch.object(recovery, "_domain_context", return_value=self.domain), \
             patch.object(recovery, "_snapshot_rows", return_value=[self.row]), \
             patch.object(recovery.cloudflare_dns, "list_zone_records", return_value=[]), \
             patch.object(
                 recovery.cloudflare_dns, "create_zone_record",
                 return_value={"created": True, "record": restored},
             ) as create, \
             patch.object(recovery, "connect", return_value=db), \
             patch.object(recovery, "_audit_start", return_value=event_id) as audit_start, \
             patch.object(recovery, "_audit_finish") as audit_finish, \
             patch.object(recovery, "_sync_managed") as sync:
            result = recovery.restore_customer_dns_defaults(
                uuid4(), self.domain["tenant_id"], "customer@example.test", [self.snapshot_id]
            )
        self.assertEqual(result["restored"], 1)
        create.assert_called_once_with("zone-1", recovery._snapshot_record(self.row))
        audit_start.assert_called_once_with(
            self.domain, self.snapshot_id, "customer@example.test", "active-record", None
        )
        audit_finish.assert_called_once_with(event_id, "succeeded", restored)
        sync.assert_called_once_with(self.domain, "replacement-record", restored)
        executed_sql = " ".join(str(call.args[0]) for call in db.cursor.return_value.__enter__.return_value.execute.call_args_list)
        self.assertIn("UPDATE picho_domain_dns_default_snapshots", executed_sql)
        self.assertIn("replacement-record", str(db.cursor.return_value.__enter__.return_value.execute.call_args))

    def test_failed_provider_restore_records_failed_audit_lifecycle(self):
        current = {"id": "active-record", **recovery._snapshot_record(self.row), "content": "192.0.2.20"}
        event_id = uuid4()
        with patch.object(recovery, "_domain_context", return_value=self.domain), \
             patch.object(recovery, "_snapshot_rows", return_value=[self.row]), \
             patch.object(recovery.cloudflare_dns, "list_zone_records", return_value=[current]), \
             patch.object(
                 recovery.cloudflare_dns, "update_zone_record",
                 side_effect=recovery.cloudflare_dns.CloudflareError("provider_unavailable"),
             ), \
             patch.object(recovery, "_audit_start", return_value=event_id), \
             patch.object(recovery, "_audit_finish") as audit_finish, \
             patch.object(recovery, "_sync_managed") as sync:
            with self.assertRaisesRegex(recovery.cloudflare_dns.CloudflareError, "provider_unavailable"):
                recovery.restore_customer_dns_defaults(
                    uuid4(), self.domain["tenant_id"], "customer@example.test", [self.snapshot_id]
                )
        audit_finish.assert_called_once_with(
            event_id, "failed", error_code="provider_unavailable"
        )
        sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()

    def test_restore_race_refuses_to_overwrite_and_records_failed_audit(self):
        event_id = uuid4()
        with patch.object(recovery, "_domain_context", return_value=self.domain), \\
             patch.object(recovery, "_snapshot_rows", return_value=[self.row]), \\
             patch.object(recovery.cloudflare_dns, "list_zone_records", return_value=[]), \\
             patch.object(
                 recovery.cloudflare_dns, "create_zone_record",
                 return_value={"created": False, "record": {"id": "concurrent-record"}},
             ) as create, \\
             patch.object(recovery, "_audit_start", return_value=event_id), \\
             patch.object(recovery, "_audit_finish") as audit_finish, \\
             patch.object(recovery, "_sync_managed") as sync:
            with self.assertRaisesRegex(ValueError, "dns_default_restore_race_requires_review"):
                recovery.restore_customer_dns_defaults(
                    uuid4(), self.domain["tenant_id"], "customer@example.test", [self.snapshot_id]
                )

        create.assert_called_once()
        audit_finish.assert_called_once_with(
            event_id, "failed", error_code="dns_default_restore_race_requires_review"
        )
        sync.assert_not_called()
