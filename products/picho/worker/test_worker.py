import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from worker.worker import validate_archive


class ArtifactValidationTests(unittest.TestCase):
    def make_zip(self, entries):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "site.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries:
                archive.writestr(name, content)
        raw = path.read_bytes()
        return path, hashlib.sha256(raw).hexdigest(), len(raw)

    def test_accepts_static_site_with_root_index(self):
        path, digest, size = self.make_zip([
            ("index.html", "<!doctype html><title>Picho</title>"),
            ("assets/site.css", "body { margin: 0 }"),
        ])
        validate_archive(path, digest, size)

    def test_rejects_archive_without_root_index(self):
        path, digest, size = self.make_zip([("about.html", "about")])
        with self.assertRaisesRegex(ValueError, "root_index_html_required"):
            validate_archive(path, digest, size)

    def test_rejects_path_traversal(self):
        path, digest, size = self.make_zip([
            ("index.html", "ok"),
            ("../outside.txt", "not allowed"),
        ])
        with self.assertRaisesRegex(ValueError, "archive_path_traversal_rejected"):
            validate_archive(path, digest, size)

    def test_rejects_backslash_paths(self):
        path, digest, size = self.make_zip([("index.html", "ok"), ("assets\\bad.js", "bad")])
        with self.assertRaisesRegex(ValueError, "archive_path_invalid"):
            validate_archive(path, digest, size)

    def test_rejects_digest_mismatch(self):
        path, _digest, size = self.make_zip([("index.html", "ok")])
        with self.assertRaisesRegex(ValueError, "artifact_sha256_mismatch"):
            validate_archive(path, "0" * 64, size)

    def test_rejects_size_mismatch(self):
        path, digest, size = self.make_zip([("index.html", "ok")])
        with self.assertRaisesRegex(ValueError, "artifact_size_mismatch"):
            validate_archive(path, digest, size + 1)

    def test_rejects_non_zip(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "site.bin"
        path.write_bytes(b"not a zip archive")
        raw = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "zip_archive_required"):
            validate_archive(path, hashlib.sha256(raw).hexdigest(), len(raw))


if __name__ == "__main__":
    unittest.main()
