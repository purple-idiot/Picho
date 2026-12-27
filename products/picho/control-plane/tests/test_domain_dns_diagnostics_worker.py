import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from app import domain_dns_diagnostics_worker


class DomainDnsDiagnosticsWorkerTests(unittest.TestCase):
    def test_due_checks_are_bounded_to_active_or_pending_ns_and_txt_connections(self):
        expected = UUID("00000000-0000-0000-0000-000000000001")
        tenant = UUID("00000000-0000-0000-0000-000000000002")
        cursor = MagicMock()
        cursor.fetchall.return_value = [{"id": expected, "tenant_id": tenant}]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch.object(domain_dns_diagnostics_worker, "_connect", return_value=connection):
            result = domain_dns_diagnostics_worker.due_dns_diagnostics(10)

        self.assertEqual(result, [(expected, str(tenant))])
        sql = cursor.execute.call_args.args[0]
        self.assertIn("connection_type IN ('ns','txt')", sql)
        self.assertIn("'pending_txt_verification'", sql)
        self.assertIn("picho_domain_dns_diagnostics", sql)
        self.assertEqual(cursor.execute.call_args.args[1], (300, 10))

    def test_rejects_invalid_batch_size(self):
        for limit in (0, 101, True, "10"):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    domain_dns_diagnostics_worker.due_dns_diagnostics(limit)

    def test_process_continues_after_transient_failure(self):
        first = UUID("00000000-0000-0000-0000-000000000001")
        second = UUID("00000000-0000-0000-0000-000000000002")
        due = [(first, "tenant-a"), (second, "tenant-b")]
        with patch.object(domain_dns_diagnostics_worker, "due_dns_diagnostics", return_value=due), \
             patch.object(
                 domain_dns_diagnostics_worker,
                 "diagnose_domain_connection",
                 side_effect=[RuntimeError("resolver unavailable"), {"status": "healthy"}],
             ):
            self.assertEqual(domain_dns_diagnostics_worker.process_due_dns_diagnostics(2), 1)


if __name__ == "__main__":
    unittest.main()
