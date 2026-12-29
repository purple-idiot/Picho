import hashlib
import io
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app as control_plane_app
from app.origin_server import app as origin_app, resolve_static_file
from app.publishing import extract_release


def make_zip(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in entries:
            archive.writestr(name, body)
    return stream.getvalue()


class StaticPublisherExtractionTests(unittest.TestCase):
    def test_extracts_nested_static_files_into_immutable_release_path(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            site_root = Path(temp) / "sites"
            artifact_root.mkdir()
            tenant_id, site_id, release_id = str(uuid4()), str(uuid4()), str(uuid4())
            data = make_zip([("index.html", b"<h1>Published</h1>"),
                             ("assets/app.css", b"body{color:black}")])
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(data)
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(site_root)}):
                target = extract_release(storage_key, tenant_id, site_id, release_id,
                                         hashlib.sha256(data).hexdigest())
            self.assertEqual((target / "index.html").read_bytes(), b"<h1>Published</h1>")
            self.assertEqual((target / "assets/app.css").read_bytes(), b"body{color:black}")
            self.assertEqual(target.stat().st_mode & 0o777, 0o755)
            self.assertEqual((target / "index.html").stat().st_mode & 0o777, 0o644)

    def test_rejects_zip_slip_before_writing_outside_release(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            site_root = Path(temp) / "sites"
            artifact_root.mkdir()
            tenant_id, site_id, release_id = str(uuid4()), str(uuid4()), str(uuid4())
            data = make_zip([("../escape.txt", b"not outside")])
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(data)
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(site_root)}):
                with self.assertRaisesRegex(ValueError, "unsafe_archive_path"):
                    extract_release(storage_key, tenant_id, site_id, release_id,
                                    hashlib.sha256(data).hexdigest())
            self.assertFalse((Path(temp) / "escape.txt").exists())

    def test_rejects_file_directory_collisions(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            artifact_root.mkdir()
            data = make_zip([("assets", b"file"), ("assets/app.js", b"child")])
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(data)
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(Path(temp) / "sites")}):
                with self.assertRaisesRegex(ValueError, "archive_path_type_collision"):
                    extract_release(storage_key, str(uuid4()), str(uuid4()), str(uuid4()),
                                    hashlib.sha256(data).hexdigest())


    def test_rejects_symlink_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            artifact_root.mkdir()
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                info = zipfile.ZipInfo("link")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "../../outside")
            data = stream.getvalue()
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(data)
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(Path(temp) / "sites")}):
                with self.assertRaisesRegex(ValueError, "archive_special_file_not_supported"):
                    extract_release(storage_key, str(uuid4()), str(uuid4()), str(uuid4()),
                                    hashlib.sha256(data).hexdigest())

    def test_rejects_reserved_environment_files(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            artifact_root.mkdir()
            data = make_zip([(".env.production", b"SECRET=value")])
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(data)
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(Path(temp) / "sites")}):
                with self.assertRaisesRegex(ValueError, "reserved_archive_path"):
                    extract_release(storage_key, str(uuid4()), str(uuid4()), str(uuid4()),
                                    hashlib.sha256(data).hexdigest())

    def test_rejects_archive_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact_root = Path(temp) / "archives"
            artifact_root.mkdir()
            storage_key = str(uuid4()) + ".zip"
            (artifact_root / storage_key).write_bytes(make_zip([("index.html", b"one")]))
            with patch.dict(os.environ, {"PICHO_ARTIFACT_ROOT":str(artifact_root),
                                         "PICHO_SITE_ROOT":str(Path(temp) / "sites")}):
                with self.assertRaisesRegex(ValueError, "release_archive_integrity_mismatch"):
                    extract_release(storage_key, str(uuid4()), str(uuid4()), str(uuid4()), "0" * 64)


class StaticOriginTests(unittest.TestCase):
    def test_resolves_only_files_inside_published_release(self):
        with tempfile.TemporaryDirectory() as temp:
            tenant_id, site_id, release_id = str(uuid4()), str(uuid4()), str(uuid4())
            root = Path(temp) / tenant_id / site_id / release_id
            root.mkdir(parents=True)
            (root / "index.html").write_text("site", encoding="utf-8")
            site = {"tenant_id":tenant_id,"site_id":site_id,"published_release_id":release_id}
            with patch.dict(os.environ, {"PICHO_SITE_ROOT":temp}):
                self.assertEqual(resolve_static_file(site, "").read_text(), "site")
                with self.assertRaises(PermissionError):
                    resolve_static_file(site, "../secret.txt")


    def test_origin_serves_only_the_resolved_published_release(self):
        with tempfile.TemporaryDirectory() as temp:
            page = Path(temp) / "index.html"
            page.write_text("<h1>Live</h1>", encoding="utf-8")
            client = TestClient(origin_app)
            with patch("app.origin_server.resolve_site", return_value={"hostname":"www.example.com"}), \
                 patch("app.origin_server.resolve_static_file", return_value=page):
                response = client.get("/", headers={"host":"www.example.com"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("Live", response.text)
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            client.close()

    def test_tls_authorization_allows_only_published_verified_domains(self):
        client = TestClient(origin_app)
        with patch("app.origin_server.resolve_site", return_value={"hostname":"www.example.com"}):
            response = client.get("/internal/tls/authorize?domain=WWW.Example.com.")
        self.assertEqual(response.status_code, 204)
        client.close()

    def test_tls_authorization_rejects_unverified_or_unpublished_domains(self):
        client = TestClient(origin_app)
        with patch("app.origin_server.resolve_site", return_value=None):
            response = client.get("/internal/tls/authorize?domain=unverified.example.com")
        self.assertEqual(response.status_code, 404)
        client.close()

    def test_tls_authorization_rejects_invalid_domain(self):
        client = TestClient(origin_app)
        response = client.get("/internal/tls/authorize?domain=localhost")
        self.assertEqual(response.status_code, 404)
        client.close()

    def test_public_origin_requires_verified_hostname_mapping(self):
        client = TestClient(origin_app)
        with patch("app.origin_server.resolve_site", return_value=None):
            response = client.get("/", headers={"host":"unverified.example.com"})
        self.assertEqual(response.status_code, 404)
        client.close()


class CustomerPublishingApiTests(unittest.TestCase):
    def setUp(self):
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(control_plane_app)
        self.tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id)
        self.headers = {"Authorization":"Bearer "+token}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()

    @patch("app.main.enqueue_publication")
    def test_publish_request_uses_authenticated_tenant(self, enqueue):
        site_id, release_id = uuid4(), uuid4()
        enqueue.return_value = {"release_id":str(release_id),"status":"queued","activated":False}
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/releases/{release_id}/publish",
                                     headers=self.headers)
        self.assertEqual(response.status_code, 200)
        enqueue.assert_called_once_with(self.tenant_id, site_id, release_id)

    @patch("app.main.rollback_release")
    def test_rollback_request_uses_authenticated_tenant(self, rollback):
        site_id, release_id = uuid4(), uuid4()
        rollback.return_value = {"release_id":str(release_id),"status":"published","rolled_back":True}
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/releases/{release_id}/rollback",
                                     headers=self.headers)
        self.assertEqual(response.status_code, 200)
        rollback.assert_called_once_with(self.tenant_id, site_id, release_id, "customer@example.test")

    def test_publish_requires_customer_authentication(self):
        response = self.client.post(f"/api/v1/customer/sites/{uuid4()}/releases/{uuid4()}/publish")
        self.assertEqual(response.status_code, 401)



class PublicationDomainMappingTests(unittest.TestCase):
    def test_first_publication_attaches_active_ns_domain_to_live_site(self):
        from unittest.mock import MagicMock, patch
        from app.publishing import complete_publication

        job = {
            "id": str(uuid4()), "tenant_id": str(uuid4()), "site_id": str(uuid4()),
            "release_id": str(uuid4()), "lease_token": str(uuid4()),
        }
        cursor = MagicMock()
        cursor.fetchone.return_value = {"id": job["site_id"]}
        cursor.rowcount = 1
        cursor.fetchall.return_value = [
            {"id": str(uuid4()), "hostname": "www.example.test"},
            {"id": str(uuid4()), "hostname": "example.test"},
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch("app.publishing._connect", return_value=connection):
            complete_publication(job)

        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any("SELECT id,hostname FROM picho_domain_connections" in sql
                            for sql in statements))
        domain_select = next(sql for sql in statements
                            if "SELECT id,hostname FROM picho_domain_connections" in sql)
        self.assertIn("connection_type IN ('ns','txt')", domain_select)
        mapping_calls = [
            call for call in cursor.execute.call_args_list
            if "INSERT INTO picho_domains" in call.args[0]
        ]
        self.assertEqual(len(mapping_calls), 2)
        self.assertTrue(all("ON CONFLICT(hostname) DO UPDATE" in call.args[0]
                            for call in mapping_calls))
        self.assertTrue(all("picho_domains.site_id=EXCLUDED.site_id" in call.args[0]
                            for call in mapping_calls))
        self.assertTrue(all(call.args[1][1] == job["tenant_id"]
                            and call.args[1][2] == job["site_id"]
                            for call in mapping_calls))

if __name__ == "__main__":
    unittest.main()
