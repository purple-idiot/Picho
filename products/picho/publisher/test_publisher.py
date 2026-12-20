"""Unit tests for publisher release activation checks."""
import tempfile
import unittest
from pathlib import Path

from publisher import verify_release_tree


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


if __name__ == "__main__":
    unittest.main()
