import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from app import domain_activation_worker


class DomainActivationWorkerTests(unittest.TestCase):
    def test_due_checks_are_limited_to_pending_ns_cloudflare_connections(self):
        expected = UUID("00000000-0000-0000-0000-000000000001")
        cursor = MagicMock()
        cursor.fetchall.return_value = [{"id": expected}]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch.object(domain_activation_worker, "_connect", return_value=connection):
            result = domain_activation_worker.due_activation_checks(10)

        self.assertEqual(result, [expected])
        sql = cursor.execute.call_args.args[0]
        self.assertIn("connection_type='ns'", sql)
        self.assertIn("provider_name='cloudflare'", sql)
        self.assertIn("status='awaiting_nameserver_delegation'", sql)
        self.assertEqual(cursor.execute.call_args.args[1], (300, 10))

    def test_rejects_invalid_batch_size(self):
        for limit in (0, 101, True, "10"):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    domain_activation_worker.due_activation_checks(limit)


if __name__ == "__main__":
    unittest.main()
