import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from pathlib import Path

from worker import publisher
from worker.publisher import extract_static_archive, safe_relative


class StaticPublisherTests(unittest.TestCase):
    def make_zip(self, entries):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "site.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries:
                archive.writestr(name, content)
        staging = Path(tmp.name) / "staging"
        staging.mkdir()
        return path, staging

    def test_extracts_static_site_without_executable_permissions(self):
        archive, staging = self.make_zip([
            ("index.html", "<h1>Hello</h1>"),
            ("assets/app.js", "console.log('client side')"),
        ])
        extract_static_archive(archive, staging)
        self.assertEqual((staging / "index.html").read_text(), "<h1>Hello</h1>")
        self.assertEqual((staging / "assets/app.js").stat().st_mode & 0o777, 0o644)

    def test_rejects_traversal(self):
        with self.assertRaisesRegex(ValueError, "archive_path_traversal_rejected"):
            safe_relative("../outside.txt")

    def test_rejects_absolute_path(self):
        with self.assertRaisesRegex(ValueError, "archive_path_traversal_rejected"):
            safe_relative("/etc/passwd")

    def test_rejects_backslash(self):
        with self.assertRaisesRegex(ValueError, "archive_path_invalid"):
            safe_relative("assets\\bad.js")

    def test_rejects_archive_without_root_index(self):
        archive, staging = self.make_zip([("about.html", "about")])
        with self.assertRaisesRegex(ValueError, "root_index_html_required"):
            extract_static_archive(archive, staging)

    def test_publish_release_atomically_switches_current_pointer(self):
        archive, _staging = self.make_zip([("index.html", "<h1>Release</h1>")])
        raw = archive.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        customer_id = "11111111-1111-4111-8111-111111111111"
        site_id = "22222222-2222-4222-8222-222222222222"
        deployment_id = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as root:
            artifact_root = Path(root) / "artifacts"
            release_root = Path(root) / "releases"
            artifact_root.mkdir()
            (artifact_root / "artifact.zip").write_bytes(raw)
            row = (deployment_id, customer_id, site_id, digest, len(raw),
                   "artifact.zip", "publish", None, None, None)
            with patch.object(publisher, "ARTIFACT_ROOT", artifact_root):
                with patch.object(publisher, "RELEASE_ROOT", release_root):
                    release = publisher.publish_release(row)
            self.assertEqual((release / "index.html").read_text(), "<h1>Release</h1>")
            current = release_root / customer_id / site_id / "current"
            self.assertTrue(current.is_symlink())
            self.assertEqual(os.readlink(current), deployment_id)
            self.assertEqual((current / "index.html").read_text(), "<h1>Release</h1>")

    def test_publish_rejects_artifact_digest_changed_after_validation(self):
        archive, _staging = self.make_zip([("index.html", "original")])
        raw = archive.read_bytes()
        customer_id = "11111111-1111-4111-8111-111111111111"
        site_id = "22222222-2222-4222-8222-222222222222"
        deployment_id = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as root:
            artifact_root = Path(root) / "artifacts"
            release_root = Path(root) / "releases"
            artifact_root.mkdir()
            (artifact_root / "artifact.zip").write_bytes(raw[:-1] + bytes([raw[-1] ^ 0x01]))
            row = (deployment_id, customer_id, site_id, hashlib.sha256(raw).hexdigest(),
                   len(raw), "artifact.zip", "publish", None, None, None)
            with patch.object(publisher, "ARTIFACT_ROOT", artifact_root):
                with patch.object(publisher, "RELEASE_ROOT", release_root):
                    with self.assertRaisesRegex(ValueError, "artifact_sha256_mismatch"):
                        publisher.publish_release(row)

    def test_rollback_switches_to_existing_immutable_release(self):
        customer_id = "11111111-1111-4111-8111-111111111111"
        site_id = "22222222-2222-4222-8222-222222222222"
        rollback_job_id = "44444444-4444-4444-8444-444444444444"
        target_release_id = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as root:
            release_root = Path(root) / "releases"
            site_root = release_root / customer_id / site_id
            target = site_root / target_release_id
            target.mkdir(parents=True)
            (target / "index.html").write_text("<h1>Previous release</h1>")
            row = (rollback_job_id, customer_id, site_id, "a" * 64, 123,
                   "unused.zip", "rollback", target_release_id, None, None)
            with patch.object(publisher, "RELEASE_ROOT", release_root):
                release = publisher.publish_release(row)
            current = site_root / "current"
            self.assertEqual(os.readlink(current), target_release_id)
            self.assertEqual((current / "index.html").read_text(), "<h1>Previous release</h1>")
            self.assertEqual(release, target)

    def test_verified_domain_maps_to_site_current_pointer(self):
        archive, _staging = self.make_zip([("index.html", "domain route")])
        raw = archive.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        customer_id = "11111111-1111-4111-8111-111111111111"
        site_id = "22222222-2222-4222-8222-222222222222"
        deployment_id = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as root:
            artifact_root = Path(root) / "artifacts"
            release_root = Path(root) / "releases"
            artifact_root.mkdir()
            (artifact_root / "artifact.zip").write_bytes(raw)
            row = (deployment_id, customer_id, site_id, digest, len(raw),
                   "artifact.zip", "publish", None, "domain-uuid", "site.example.com")
            with patch.object(publisher, "ARTIFACT_ROOT", artifact_root):
                with patch.object(publisher, "RELEASE_ROOT", release_root):
                    publisher.publish_release(row)
            domain_link = release_root / "domains" / "site.example.com"
            self.assertTrue(domain_link.is_symlink())
            self.assertEqual((domain_link / "index.html").read_text(), "domain route")

    def test_domain_route_conflict_does_not_switch_active_release(self):
        archive, _staging = self.make_zip([("index.html", "new release")])
        raw = archive.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        customer_id = "11111111-1111-4111-8111-111111111111"
        site_id = "22222222-2222-4222-8222-222222222222"
        old_release_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        new_deployment_id = "33333333-3333-4333-8333-333333333333"
        with tempfile.TemporaryDirectory() as root:
            artifact_root = Path(root) / "artifacts"
            release_root = Path(root) / "releases"
            site_root = release_root / customer_id / site_id
            old_release = site_root / old_release_id
            old_release.mkdir(parents=True)
            (old_release / "index.html").write_text("old release")
            os.symlink(old_release_id, site_root / "current")
            (release_root / "domains" / "site.example.com").mkdir(parents=True)
            artifact_root.mkdir()
            (artifact_root / "artifact.zip").write_bytes(raw)
            row = (new_deployment_id, customer_id, site_id, digest, len(raw),
                   "artifact.zip", "publish", None, "domain-uuid", "site.example.com")
            with patch.object(publisher, "ARTIFACT_ROOT", artifact_root):
                with patch.object(publisher, "RELEASE_ROOT", release_root):
                    with self.assertRaisesRegex(ValueError, "domain_route_path_conflict"):
                        publisher.publish_release(row)
            self.assertEqual(os.readlink(site_root / "current"), old_release_id)


if __name__ == "__main__":
    unittest.main()
