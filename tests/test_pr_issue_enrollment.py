"""The public issue enrollment uses the exact bundled GitHub metadata bytes."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchtrial import pr_issue_enrollment as enrollment


class SnapshotTests(unittest.TestCase):
    def test_changed_but_valid_json_does_not_match_the_byte_pin(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "issue.json"
            path.write_bytes(enrollment.SNAPSHOT_PATH.read_bytes() + b"\n")
            with patch.object(enrollment, "SNAPSHOT_PATH", path), self.assertRaisesRegex(ValueError, "SHA-256 pin"):
                enrollment.datasette_snapshot_source("test-reviewers")

    def test_digest_alone_cannot_enroll_a_different_github_issue(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "issue.json"
            raw = enrollment.SNAPSHOT_PATH.read_bytes().replace(b'/issues/1980"', b'/issues/2858"')
            path.write_bytes(raw)
            with (patch.object(enrollment, "SNAPSHOT_PATH", path),
                  patch.object(enrollment, "SNAPSHOT_SHA256", sha256(raw).hexdigest()),
                  self.assertRaisesRegex(ValueError, "GitHub identity")):
                enrollment.datasette_snapshot_source("test-reviewers")

    def test_does_not_follow_a_symlink_in_place_of_the_packaged_snapshot(self):
        with TemporaryDirectory() as folder:
            alias = Path(folder) / "issue.json"
            alias.symlink_to(enrollment.SNAPSHOT_PATH)
            with patch.object(enrollment, "SNAPSHOT_PATH", alias), self.assertRaises(OSError):
                enrollment.datasette_snapshot_source("test-reviewers")
