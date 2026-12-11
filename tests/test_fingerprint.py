import os
import tempfile
import unittest
from pathlib import Path

from scripts.harness import HarnessError, build_snapshot_manifest, snapshot_fingerprint


class FingerprintTests(unittest.TestCase):
    def test_fingerprint_is_order_independent_and_byte_sensitive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "a.txt").write_text("a", encoding="utf-8")
            (root / "ю.txt").write_text("b", encoding="utf-8")
            first = snapshot_fingerprint(root, ["ю.txt", "a.txt"])
            second = snapshot_fingerprint(root, ["a.txt", "ю.txt"])
            self.assertEqual(first, second)
            (root / "a.txt").write_text("changed", encoding="utf-8")
            self.assertNotEqual(first, snapshot_fingerprint(root, ["a.txt", "ю.txt"]))

    def test_manifest_has_canonical_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "empty.txt").write_bytes(b"")
            self.assertEqual(
                build_snapshot_manifest(root, ["empty.txt"]),
                [f"empty.txt | 0 | {'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'}"],
            )

    def test_path_traversal_and_symlink_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            outside = root.parent / f"outside-{root.name}.txt"
            outside.write_text("outside", encoding="utf-8")
            self.addCleanup(outside.unlink, missing_ok=True)
            with self.assertRaises(HarnessError):
                snapshot_fingerprint(root, [f"../{outside.name}"])
            if hasattr(os, "symlink"):
                link = root / "link.txt"
                try:
                    link.symlink_to(outside)
                except OSError:
                    self.skipTest("symlinks are unavailable in this Windows environment")
                with self.assertRaises(HarnessError):
                    snapshot_fingerprint(root, ["link.txt"])


if __name__ == "__main__":
    unittest.main()
