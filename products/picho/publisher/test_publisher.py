"""Unit tests for publisher release activation checks."""
import os
import tempfile
import unittest
from unittest.mock import patch

import publisher
from pathlib import Path

from publisher import current_release_target, probe_release_http, restore_current_release, verify_release_tree


class ReleaseTreeVerificationTests(unittest.TestCase):
    def make_release(self, root):
        release = root / "release"
        release.mkdir()
        (release / "index.html").write_text("<!doctype html><title>ok</title>", encoding="utf-8")
        return release

    def test_accepts_readable_static_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            (release / "assets").mkdir()
            (release / "assets" / "site.css").write_text("body{}", encoding="utf-8")
            verify_release_tree(release)

    def test_rejects_missing_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "release"
            release.mkdir()
            with self.assertRaisesRegex(ValueError, "release_index_missing"):
                verify_release_tree(release)

    def test_rejects_empty_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            (release / "index.html").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "release_index_empty"):
                verify_release_tree(release)

    def test_rejects_symlinked_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            outside = Path(tmp) / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (release / "leak.txt").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "release_symlink_rejected"):
                verify_release_tree(release)

    def test_rejects_symlinked_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("secret", encoding="utf-8")
            (release / "linked").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "release_symlink_rejected"):
                verify_release_tree(release)

    def test_rejects_symlinked_release_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            actual = self.make_release(base)
            link = base / "release-link"
            link.symlink_to(actual, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "release_root_invalid"):
                verify_release_tree(link)

    def test_rollback_rejects_tampered_release_tree_before_activation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            customer_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            site_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            target_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
            site_root = root / customer_id / site_id
            release = site_root / target_id
            release.mkdir(parents=True)
            (release / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            outside = root / "outside.txt"
            outside.write_text("sensitive", encoding="utf-8")
            (release / "leak.txt").symlink_to(outside)
            row = (
                "dddddddd-dddd-4ddd-8ddd-dddddddddddd", customer_id, site_id,
                "0" * 64, 1, "unused", "rollback", target_id, None, None,
            )
            with patch.object(publisher, "RELEASE_ROOT", root):
                with self.assertRaisesRegex(ValueError, "release_symlink_rejected"):
                    publisher.publish_release(row)
            self.assertFalse((site_root / "current").exists())

    def test_http_probe_accepts_html_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            status_code, duration_ms = probe_release_http(release)
            self.assertEqual(status_code, 200)
            self.assertGreaterEqual(duration_ms, 0)

    def test_http_probe_rejects_non_html_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = self.make_release(Path(tmp))
            (release / "index.html").write_text("not html", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "health_check_index_not_html"):
                probe_release_http(release)

    def test_failed_activation_restores_previous_release_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            previous = self.make_release(site)
            previous.rename(site / "known-good")
            failed = site / "failed"
            failed.mkdir()
            (failed / "index.html").write_text("broken", encoding="utf-8")
            (site / "current").symlink_to("known-good")
            target = current_release_target(site)
            with self.assertRaisesRegex(ValueError, "health_check_index_not_html"):
                probe_release_http(failed)
            restore_current_release(site, target)
            self.assertEqual(os.readlink(site / "current"), "known-good")

    def test_failed_first_activation_removes_current_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "current").symlink_to("failed")
            restore_current_release(site, None)
            self.assertFalse((site / "current").exists())


if __name__ == "__main__":
    unittest.main()
