"""The fixed Linux generator must not mount an altered dependency tree."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchtrial.pr_vendor_pin import tree_digest


class VendorPinTests(unittest.TestCase):
    def test_tree_digest_detects_transitive_dependency_changes(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "synapse").mkdir(mode=0o700)
            dependency = root / "synapse" / "module.js"
            dependency.write_bytes(b"original package")
            approved = tree_digest(root)
            dependency.write_bytes(b"modified package")
            self.assertNotEqual(tree_digest(root), approved)

    def test_unknown_symlink_is_not_hashed_or_followed(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "unreviewed-link").symlink_to("/no-such-file")
            with self.assertRaises(ValueError):
                tree_digest(root)
