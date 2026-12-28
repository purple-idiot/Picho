"""End-to-end customer journey against the migrated PostgreSQL schema.

This is intentionally a real API + database + filesystem test. SMTP is mocked only
at the delivery boundary; the one-time verification token is consumed by the API.
"""
import io
import os
import tempfile
from types import SimpleNamespace
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.publishing import claim_publication, complete_publication, extract_release


SECRET = "picho-e2e-test-secret-with-at-least-32-bytes"


def site_archive(body: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("index.html", body)
    return stream.getvalue()


@unittest.skipUnless(
    os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
    "requires dedicated PostgreSQL integration job",
)
class CustomerJourneyPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, {
            "PICHO_BOOTSTRAP_EMAIL": "operator-e2e@example.test",
            "PICHO_BOOTSTRAP_PASSWORD": "operator-e2e-password",
            "PICHO_AUTH_SECRET": SECRET,
        })
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="picho-e2e-")
        self.artifacts = Path(self.temp.name) / "artifacts"
        self.sites = Path(self.temp.name) / "sites"
        self.paths = patch.dict(os.environ, {
            "PICHO_ARTIFACT_ROOT": str(self.artifacts),
            "PICHO_SITE_ROOT": str(self.sites),
        })
        self.paths.start()
        self.client = TestClient(app)
        self.tenant_id = None
        self.customer_id = None

    def tearDown(self):
        self.client.close()
        if self.tenant_id:
            import psycopg
            with psycopg.connect(
                host=os.getenv("PGHOST", "127.0.0.1"),
                port=int(os.getenv("PGPORT", "5432")),
                dbname=os.getenv("PGDATABASE", "picho"),
                user=os.getenv("PGUSER", "picho"),
                password=os.getenv("PGPASSWORD", ""),
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("DELETE FROM picho_auth_sessions WHERE tenant_id=%s OR subject=(SELECT email FROM picho_customers WHERE id=%s)", (self.tenant_id, self.customer_id))
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s", (self.tenant_id,))
                    if self.customer_id:
                        cursor.execute("DELETE FROM picho_customers WHERE id=%s", (self.customer_id,))
        self.paths.stop()
        self.temp.cleanup()

    def test_operator_provision_login_publish_and_rollback_customer_site(self):
        email = "journey-" + self.id().split(".")[-1].replace("_", "-") + "@example.test"
        slug = "journey-" + os.urandom(5).hex()
        operator_login = self.client.post("/api/v1/auth/login", json={
            "email": "operator-e2e@example.test",
            "password": "operator-e2e-password",
        })
        self.assertEqual(operator_login.status_code, 200, operator_login.text)
        operator_token = operator_login.json()["access_token"]
        provisioning = self.client.post("/api/v1/admin/customers", json={
            "email": email,
            "password": "a-strong-e2e-password",
            "workspace_name": "Picho E2E Workspace",
            "workspace_slug": slug,
            "hosting_plan_slug": "picho-test-shared",
        }, headers={"Authorization": "Bearer " + operator_token})
        self.assertEqual(provisioning.status_code, 201, provisioning.text)
        self.assertEqual(provisioning.json()["status"], "active")

        import psycopg
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT id FROM picho_customers WHERE email=%s", (email,))
                self.customer_id = str(cursor.fetchone()[0])
        self.tenant_id = provisioning.json()["customer"]["tenant_id"]
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT hosting_plan_slug FROM picho_tenants WHERE id=%s", (self.tenant_id,))
                self.assertEqual(cursor.fetchone()[0], "picho-test-shared")
        login = self.client.post("/api/v1/customers/token", json={
            "email": email, "password": "a-strong-e2e-password",
        })
        self.assertEqual(login.status_code, 200, login.text)
        customer_headers = {"Authorization": "Bearer " + login.json()["access_token"]}

        workspace = self.client.get("/api/v1/customer/workspace", headers=customer_headers)
        self.assertEqual(workspace.status_code, 200, workspace.text)
        self.assertEqual(workspace.json()["id"], self.tenant_id)

        created = self.client.post("/api/v1/customer/sites", headers=customer_headers, json={
            "name": "Journey Website", "slug": "journey-website", "plan": "shared",
        })
        self.assertEqual(created.status_code, 201, created.text)
        site_id = created.json()["id"]
        updated_site = self.client.patch(f"/api/v1/customer/sites/{site_id}",
            headers=customer_headers, json={
                "name": "Journey Website Updated", "slug": "journey-website-updated", "plan": "dedicated",
            })
        self.assertEqual(updated_site.status_code, 200, updated_site.text)
        self.assertEqual(updated_site.json()["name"], "Journey Website Updated")

        # Exercise domain reassignment and safe verified-domain disable/delete against PostgreSQL.
        second_site = self.client.post("/api/v1/customer/sites", headers=customer_headers, json={
            "name": "Journey Secondary Website", "slug": "journey-secondary", "plan": "shared",
        })
        self.assertEqual(second_site.status_code, 201, second_site.text)
        domain_created = self.client.post("/api/v1/customer/domains", headers=customer_headers, json={
            "site_id": site_id, "hostname": "www-" + slug + ".example.test",
        })
        self.assertEqual(domain_created.status_code, 201, domain_created.text)
        domain_id = domain_created.json()["id"]
        reassigned = self.client.patch(f"/api/v1/customer/domains/{domain_id}",
            headers=customer_headers, json={"site_id": second_site.json()["id"]})
        self.assertEqual(reassigned.status_code, 200, reassigned.text)
        self.assertEqual(reassigned.json()["site_id"], second_site.json()["id"])
        # Exercise the real PostgreSQL-backed TXT token rotation, persistence and audit trail.
        original_verification_token = domain_created.json()["verification_token"]
        rotated_token_response = self.client.post(
            f"/api/v1/customer/domains/{domain_id}/regenerate-token",
            headers=customer_headers,
        )
        self.assertEqual(rotated_token_response.status_code, 200, rotated_token_response.text)
        verification_token = rotated_token_response.json()["verification_token"]
        self.assertNotEqual(verification_token, original_verification_token)
        listed_domains = self.client.get("/api/v1/customer/domains", headers=customer_headers)
        self.assertEqual(listed_domains.status_code, 200, listed_domains.text)
        persisted_domain = next(item for item in listed_domains.json() if item["id"] == domain_id)
        self.assertEqual(persisted_domain["verification_token"], verification_token)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT action FROM picho_domain_audit WHERE domain_id=%s ORDER BY created_at DESC LIMIT 1",
                    (domain_id,),
                )
                self.assertEqual(cursor.fetchone()[0], "verification_token_regenerated")

        # A token rotation during DNS lookup must invalidate the stale answer.
        # The resolver returns the token observed before the concurrent rotation.
        stale_token = verification_token
        with patch("app.domains.dns.resolver.Resolver") as resolver_type:
            def rotate_while_resolving(*_args, **_kwargs):
                from app.domains import regenerate_domain_token
                regenerate_domain_token(self.tenant_id, UUID(domain_id), "journey-race-test")
                return [SimpleNamespace(strings=[stale_token.encode("utf-8")])]
            resolver_type.return_value.resolve.side_effect = rotate_while_resolving
            stale_verification = self.client.post(
                f"/api/v1/customer/domains/{domain_id}/verify", headers=customer_headers,
            )
        self.assertEqual(stale_verification.status_code, 200, stale_verification.text)
        self.assertEqual(stale_verification.json()["status"], "pending")
        listed_after_race = self.client.get(
            "/api/v1/customer/domains", headers=customer_headers,
        )
        current_domain = next(item for item in listed_after_race.json() if item["id"] == domain_id)
        verification_token = current_domain["verification_token"]
        self.assertNotEqual(verification_token, stale_token)

        # The newly issued TXT value can then verify the domain successfully.
        with patch("app.domains.dns.resolver.Resolver") as resolver_type:
            resolver_type.return_value.resolve.return_value = [
                SimpleNamespace(strings=[verification_token.encode("utf-8")])
            ]
            verified_domain = self.client.post(
                f"/api/v1/customer/domains/{domain_id}/verify", headers=customer_headers,
            )
        self.assertEqual(verified_domain.status_code, 200, verified_domain.text)
        self.assertEqual(verified_domain.json()["status"], "verified")

        release_ids = []
        publication_jobs = []
        for version, html in (("v1", b"<h1>Version one</h1>"),
                              ("v2", b"<h1>Version two</h1>")):
            uploaded = self.client.post(
                f"/api/v1/customer/sites/{site_id}/releases",
                headers=customer_headers,
                files={"file": (f"{version}.zip", site_archive(html), "application/zip")},
            )
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            release_id = uploaded.json()["id"]
            release_ids.append(release_id)
            selected = self.client.post(
                f"/api/v1/customer/sites/{site_id}/releases/{release_id}/select",
                headers=customer_headers,
            )
            self.assertEqual(selected.status_code, 200, selected.text)
            queued = self.client.post(
                f"/api/v1/customer/sites/{site_id}/releases/{release_id}/publish",
                headers=customer_headers,
            )
            self.assertEqual(queued.status_code, 200, queued.text)
            self.assertEqual(queued.json()["status"], "queued")

            # Claim both jobs before completing either one. This models parallel
            # workers and allows the newer release to finish before the older one.
            job = claim_publication("picho-e2e-publisher")
            self.assertIsNotNone(job)
            self.assertEqual(str(job["release_id"]), release_id)
            published_path = extract_release(
                job["storage_key"], str(job["tenant_id"]), str(job["site_id"]),
                str(job["release_id"]), job["sha256"],
            )
            self.assertEqual((published_path / "index.html").read_bytes(), html)
            publication_jobs.append(job)

        complete_publication(publication_jobs[1])
        suspended_during_publication = self.client.post(
            f"/api/v1/customer/sites/{site_id}/suspend", headers=customer_headers,
        )
        self.assertEqual(suspended_during_publication.status_code, 200,
                         suspended_during_publication.text)
        complete_publication(publication_jobs[0])
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT published_release_id,status FROM picho_sites WHERE tenant_id=%s AND id=%s",
                               (self.tenant_id, site_id))
                publication_state = cursor.fetchone()
                self.assertEqual(str(publication_state[0]), release_ids[1])
                self.assertEqual(publication_state[1], "suspended")
        reactivated_after_race = self.client.post(
            f"/api/v1/customer/sites/{site_id}/reactivate", headers=customer_headers,
        )
        self.assertEqual(reactivated_after_race.status_code, 200, reactivated_after_race.text)

        from app.auth import issue_access_token
        other_tenant = str(UUID(int=int.from_bytes(os.urandom(16), "big")))
        other_customer = str(uuid4())
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO picho_tenants (id,name,slug) VALUES (%s,%s,%s)",
                    (other_tenant, "Other E2E Tenant", "other-" + other_tenant[:10]),
                )
                cursor.execute(
                    """INSERT INTO picho_customers
                       (id,email,password_hash,email_verified_at)
                       VALUES (%s,%s,%s,NOW())""",
                    (other_customer, "other-e2e@example.test", "integration-only-not-a-password-hash"),
                )
                cursor.execute(
                    """INSERT INTO picho_tenant_memberships (tenant_id,customer_id,role)
                       VALUES (%s,%s,'owner')""",
                    (other_tenant, other_customer),
                )
        try:
            from app.sessions import create_session
            other_identity = {
                "sub": "other-e2e@example.test",
                "role": "customer",
                "tenant_id": other_tenant,
            }
            other_session_id = create_session(other_identity, 3600)
            other_token = issue_access_token(
                "other-e2e@example.test", "customer", SECRET,
                tenant_id=other_tenant, session_id=other_session_id,
            )
            other_headers = {"Authorization": "Bearer " + other_token}
            hidden = self.client.get(
                f"/api/v1/customer/sites/{site_id}/releases", headers=other_headers,
            )
            self.assertEqual(hidden.status_code, 200, hidden.text)
            self.assertEqual(hidden.json(), [])
        finally:
            with psycopg.connect(
                host=os.getenv("PGHOST", "127.0.0.1"),
                port=int(os.getenv("PGPORT", "5432")),
                dbname=os.getenv("PGDATABASE", "picho"),
                user=os.getenv("PGUSER", "picho"),
                password=os.getenv("PGPASSWORD", ""),
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("DELETE FROM picho_auth_sessions WHERE tenant_id=%s", (other_tenant,))
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s", (other_tenant,))
                    cursor.execute("DELETE FROM picho_customers WHERE id=%s", (other_customer,))

        # A verified domain can move to a live website, then be disabled and deleted safely.
        live_reassignment = self.client.patch(
            f"/api/v1/customer/domains/{domain_id}", headers=customer_headers,
            json={"site_id": site_id},
        )
        self.assertEqual(live_reassignment.status_code, 200, live_reassignment.text)
        self.assertEqual(live_reassignment.json()["site_id"], site_id)
        disabled = self.client.post(f"/api/v1/customer/domains/{domain_id}/disable",
                                    headers=customer_headers)
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["status"], "disabled")
        # A stale or repeated TXT verification request must never undo an
        # explicit disable operation and silently restore public routing.
        with patch("app.domains.dns.resolver.Resolver") as resolver_type:
            resolver_type.return_value.resolve.return_value = [
                SimpleNamespace(strings=[verification_token.encode("utf-8")])
            ]
            disabled_recheck = self.client.post(
                f"/api/v1/customer/domains/{domain_id}/verify", headers=customer_headers,
            )
        self.assertEqual(disabled_recheck.status_code, 200, disabled_recheck.text)
        self.assertEqual(disabled_recheck.json()["status"], "disabled")
        removed = self.client.delete(f"/api/v1/customer/domains/{domain_id}/disabled",
                                     headers=customer_headers)
        self.assertEqual(removed.status_code, 200, removed.text)

        # Empty-site deletion is permitted and its audit record survives the site row.
        deleted_secondary = self.client.delete(
            f"/api/v1/customer/sites/{second_site.json()['id']}", headers=customer_headers,
        )
        self.assertEqual(deleted_secondary.status_code, 200, deleted_secondary.text)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"), port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"), user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT action FROM picho_site_audit WHERE tenant_id=%s AND site_id=%s",
                               (self.tenant_id, second_site.json()["id"]))
                self.assertEqual([row[0] for row in cursor.fetchall()], ["deleted"])

        rollback = self.client.post(
            f"/api/v1/customer/sites/{site_id}/releases/{release_ids[0]}/rollback",
            headers=customer_headers,
        )
        self.assertEqual(rollback.status_code, 200, rollback.text)
        self.assertTrue(rollback.json()["rolled_back"])
        publications = self.client.get(
            f"/api/v1/customer/sites/{site_id}/publications", headers=customer_headers,
        )
        self.assertEqual(publications.status_code, 200, publications.text)
        live = [item["id"] for item in publications.json() if item["is_live"]]
        self.assertEqual(live, [release_ids[0]])

        suspended = self.client.post(f"/api/v1/customer/sites/{site_id}/suspend",
                                     headers=customer_headers)
        self.assertEqual(suspended.status_code, 200, suspended.text)
        rollback_while_suspended = self.client.post(
            f"/api/v1/customer/sites/{site_id}/releases/{release_ids[1]}/rollback",
            headers=customer_headers,
        )
        self.assertEqual(rollback_while_suspended.status_code, 200,
                         rollback_while_suspended.text)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("""SELECT selected_release_id,published_release_id,status
                    FROM picho_sites WHERE tenant_id=%s AND id=%s""",
                    (self.tenant_id, site_id))
                rollback_state = cursor.fetchone()
                self.assertEqual(str(rollback_state[0]), release_ids[1])
                self.assertEqual(str(rollback_state[1]), release_ids[1])
                self.assertEqual(rollback_state[2], "suspended")
        reactivated = self.client.post(f"/api/v1/customer/sites/{site_id}/reactivate",
                                       headers=customer_headers)
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("""SELECT action FROM picho_site_audit
                    WHERE tenant_id=%s AND site_id=%s ORDER BY created_at""",
                    (self.tenant_id, site_id))
                actions = [row[0] for row in cursor.fetchall()]
        self.assertIn("metadata_updated", actions)
        self.assertIn("release_rolled_back", actions)
        self.assertEqual(actions.count("release_rolled_back"), 2)
        self.assertIn("suspended", actions)
        self.assertIn("reactivated", actions)


if __name__ == "__main__":
    unittest.main()
