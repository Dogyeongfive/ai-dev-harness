"""Content verification catches changes that commit-only checks miss."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from ai_dev_harness.repository import snapshot
from ai_dev_harness.errors import HarnessError


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "source.py").write_text("value = 1\n")
        (self.root / ".gitignore").write_text("cache/\n")

    def digest(self):
        return snapshot(self.root)["digest"]

    def test_untracked_content_edit_and_delete_change_digest(self):
        before = self.digest()
        (self.root / "source.py").write_text("value = 2\n")
        self.assertNotEqual(before, self.digest())
        (self.root / "source.py").unlink()
        self.assertNotEqual(before, self.digest())

    def test_ignored_generated_output_does_not_invalidate(self):
        before = self.digest()
        (self.root / "cache").mkdir()
        (self.root / "cache" / "test.log").write_text("result")
        self.assertEqual(before, self.digest())

    def test_symlink_checkout_root_matches_resolved_snapshot(self):
        alias = self.root.parent / (self.root.name + "-alias")
        alias.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(alias.unlink)
        before = snapshot(alias)
        self.assertEqual(before, snapshot(self.root))
        (self.root / "source.py").write_text("value = 2\n")
        self.assertNotEqual(before, snapshot(alias))
        self.assertEqual(snapshot(alias), snapshot(self.root))

    def test_tracked_deletion_and_staging_invalidate(self):
        before = self.digest()
        subprocess.run(["git", "-C", str(self.root), "add", "source.py"], check=True)
        staged = self.digest()
        self.assertNotEqual(before, staged)
        (self.root / "source.py").unlink()
        self.assertNotEqual(staged, self.digest())

    def test_symlink_hashes_target_without_following_external_content(self):
        outside = self.root.parent / (self.root.name + "-external")
        outside.write_text("private-one")
        self.addCleanup(outside.unlink)
        (self.root / "link").symlink_to(outside)
        before = self.digest()
        outside.write_text("private-two")
        self.assertEqual(before, self.digest())
        (self.root / "link").unlink()
        (self.root / "link").symlink_to("another-location")
        self.assertNotEqual(before, self.digest())

    def test_execute_bit_changes_digest(self):
        before = self.digest()
        os.chmod(self.root / "source.py", 0o755)
        self.assertNotEqual(before, self.digest())


if __name__ == "__main__":
    unittest.main()
