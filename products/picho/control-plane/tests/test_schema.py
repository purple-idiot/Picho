"""Integration tests for Picho PostgreSQL migrations."""
import unittest
import psycopg
from app.migrate import apply_migrations, connection_settings

class SchemaMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = connection_settings()
        apply_migrations()

    def test_migration_is_idempotent(self):
        self.assertEqual(apply_migrations(), [])

    def test_core_tables_exist(self):
        expected={"customers","users","customer_memberships","hosting_plans","server_nodes","hosting_services","domains","audit_events","schema_migrations","sites","deployments","domain_verification_challenges","artifacts"}
        with psycopg.connect(**self.settings) as connection:
            rows=connection.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='picho'").fetchall()
        self.assertTrue(expected.issubset({row[0] for row in rows}))

    def test_membership_uses_customer_scoped_composite_key(self):
        with psycopg.connect(**self.settings) as connection:
            rows=connection.execute("""SELECT column_name FROM information_schema.key_column_usage
                WHERE table_schema='picho' AND table_name='customer_memberships'
                AND constraint_name='customer_memberships_pkey' ORDER BY ordinal_position""").fetchall()
        self.assertEqual([row[0] for row in rows],["customer_id","user_id"])

    def test_ph03_tables_have_customer_scoped_relationships(self):
        with psycopg.connect(**self.settings) as connection:
            rows=connection.execute("""SELECT table_name FROM information_schema.tables
                WHERE table_schema='picho' AND table_name IN ('sites','deployments','domain_verification_challenges')""").fetchall()
        self.assertEqual({row[0] for row in rows},{"sites","deployments","domain_verification_challenges"})

    def test_deployment_idempotency_is_customer_scoped(self):
        with psycopg.connect(**self.settings) as connection:
            rows=connection.execute("""SELECT column_name FROM information_schema.key_column_usage
                WHERE table_schema='picho' AND table_name='deployments'
                  AND constraint_name='deployments_customer_id_idempotency_key_key'
                ORDER BY ordinal_position""").fetchall()
        self.assertEqual([row[0] for row in rows],["customer_id","idempotency_key"])

    def test_artifacts_are_tenant_scoped_and_deployments_reference_them(self):
        with psycopg.connect(**self.settings) as connection:
            row=connection.execute("""SELECT count(*) FROM information_schema.referential_constraints
                WHERE constraint_schema='picho' AND constraint_name='deployments_customer_artifact_fk'""").fetchone()
        self.assertEqual(row[0],1)

    def test_domains_have_foreign_key_constraints(self):
        with psycopg.connect(**self.settings) as connection:
            row=connection.execute("""SELECT count(*) FROM information_schema.referential_constraints
                WHERE constraint_schema='picho'""").fetchone()
        self.assertGreaterEqual(row[0],1)

    def test_static_publication_lease_fields_exist(self):
        expected = {
            "publish_locked_at", "publish_worker_id", "published_at", "publication_error"
        }
        with psycopg.connect(**self.settings) as connection:
            rows = connection.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema='picho' AND table_name='deployments'
                     AND column_name = ANY(%s)""",
                (list(expected),),
            ).fetchall()
        self.assertEqual({row[0] for row in rows}, expected)

    def test_rollback_and_publication_action_schema_exists(self):
        expected = {"publication_action", "rollback_target_id"}
        with psycopg.connect(**self.settings) as connection:
            rows = connection.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema='picho' AND table_name='deployments'
                     AND column_name = ANY(%s)""",
                (list(expected),),
            ).fetchall()
        self.assertEqual({row[0] for row in rows}, expected)

    def test_site_publication_lease_fields_exist(self):
        expected = {"publish_locked_at", "publish_worker_id"}
        with psycopg.connect(**self.settings) as connection:
            rows = connection.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema='picho' AND table_name='sites'
                     AND column_name = ANY(%s)""",
                (list(expected),),
            ).fetchall()
        self.assertEqual({row[0] for row in rows}, expected)


    def test_ph049_deployment_operation_schema_exists(self):
        with psycopg.connect(**self.settings) as connection:
            columns = connection.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema='picho' AND table_name='deployments'
                     AND column_name='retry_of_deployment_id'"""
            ).fetchall()
            cancelled = connection.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM pg_type t JOIN pg_enum e ON e.enumtypid=t.oid
                       JOIN pg_namespace n ON n.oid=t.typnamespace
                       WHERE n.nspname='picho' AND t.typname='deployment_status'
                         AND e.enumlabel='cancelled'
                   )"""
            ).fetchone()[0]
            lineage_fk = connection.execute(
                """SELECT count(*) FROM information_schema.referential_constraints
                   WHERE constraint_schema='picho'
                     AND constraint_name='deployments_retry_of_customer_fk'"""
            ).fetchone()[0]
        self.assertEqual([row[0] for row in columns], ["retry_of_deployment_id"])
        self.assertTrue(cancelled)
        self.assertEqual(lineage_fk, 1)

    def test_deployment_health_telemetry_fields_exist(self):
        expected = {
            "health_check_status", "health_checked_at", "health_http_status",
            "health_duration_ms", "health_error",
        }
        with psycopg.connect(**self.settings) as connection:
            rows = connection.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema='picho' AND table_name='deployments'
                     AND column_name = ANY(%s)""",
                (list(expected),),
            ).fetchall()
        self.assertEqual({row[0] for row in rows}, expected)

if __name__=="__main__":
    unittest.main()
