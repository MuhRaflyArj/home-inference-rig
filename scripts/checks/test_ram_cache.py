import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ram_cache import sync_cache


class CacheTest(unittest.TestCase):
    def test_only_tracked_files_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp).resolve()
            root = mount / "hir"
            source = mount / "other"
            source.write_text("other")
            target = root / "weights"
            sync_cache(root, [(source, target)], False)
            replacement = root / "user"
            sync_cache(root, [(source, target), (source, replacement)], False)
            replacement.write_text("user")
            extra = root / "extra"
            extra.write_text("extra")
            sync_cache(root, [], True)
            self.assertTrue(target.exists())
            sync_cache(root, [], False)
            self.assertFalse(target.exists())
            self.assertEqual(replacement.read_text(), "user")
            self.assertEqual(source.read_text(), "other")
            self.assertEqual(extra.read_text(), "extra")
            with self.assertRaises(SystemExit):
                sync_cache(root, [(source, extra)], False)
            (root / "link").symlink_to(mount)
            with self.assertRaises(SystemExit):
                sync_cache(root, [(source, root / "link/other")], False)
            self.assertEqual(source.read_text(), "other")

    def test_rejects_malformed_manifest_without_touching_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp).resolve()
            root = mount / "hir"
            root.mkdir()
            source = mount / "other"
            source.write_text("other")
            target = root / "copied"
            sync_cache(root, [(source, target)], False)
            manifest = root / ".hir-files.json"
            for bad in ("{", "[]", '{"copied": "bad"}', '{"copied": [1, "x"]}'):
                manifest.write_text(bad)
                with self.assertRaisesRegex(SystemExit, "manifest"):
                    sync_cache(root, [], False)
                self.assertTrue(target.exists())
                self.assertEqual(source.read_text(), "other")


if __name__ == "__main__":
    unittest.main()
