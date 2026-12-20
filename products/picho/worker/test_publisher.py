import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
