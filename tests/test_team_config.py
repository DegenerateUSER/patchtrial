"""Admin-only configuration for one PatchTrial team."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchtrial.team_config import TeamConfig


def example(key, **changes):
    return {"version": 1, "team_id": "demo-team", "repository": "simonw/datasette",
            "repository_id": 107914493, "operator_names": ["alice"],
            "reviewed_issue": {"number": 1681, "github_id": 1177101697, "case_id": "datasette-1681"},
            "github_app": {"client_id": "Iv23SyntheticFixture", "installation_id": 56,
                           "private_key_file": str(key)}, "worker_image_id": None, **changes}


class TeamConfigTests(unittest.TestCase):
    def test_loads_private_config_with_metadata_only_or_explicit_review_opt_in(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "team.json"
            payload = example(path.with_suffix(".pem"))
            path.write_text(json.dumps(payload), encoding="utf-8")
            path.chmod(0o600)
            team = TeamConfig.load(path)
            self.assertEqual(team.team_id, "demo-team")
            self.assertEqual(team.operator_names, ("alice",))
            self.assertTrue(team.curated(1681, 1177101697))
            self.assertFalse(team.curated(1681, 4321))
            self.assertFalse(team.curated(99, 1177101697))
            self.assertIsNone(team.worker_image_id)
            metadata = TeamConfig.model_validate({**payload, "repository": "acme/widgets", "repository_id": 321,
                                                  "reviewed_issue": None})
            self.assertFalse(metadata.curated(1681, 1234))

    def test_team_can_track_only_the_fixed_case_in_its_own_repository(self):
        team = TeamConfig.model_validate(example(Path("/private/app.pem"), repository="acme/tracker",
            repository_id=321, reviewed_issue={"number": 99, "github_id": 4567, "case_id": "datasette-1681"}))
        self.assertTrue(team.curated(99, 4567))

    def test_existing_v1_datasette_issue_in_a_kanboard_named_tracker_remains_valid(self):
        shared = example(Path("/private/app.pem"), repository="kanboard/kanboard", repository_id=16238673,
                         reviewed_issue={"number": 99, "github_id": 4567, "case_id": "datasette-1681"})
        team = TeamConfig.model_validate(shared)
        self.assertTrue(team.curated(99, 4567))
        self.assertEqual(team.replays[0].case_id, "datasette-1681")

    def test_config_rejects_symlinks_public_files_and_duplicate_keys(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "team.json"
            path.write_text(json.dumps(example(root / "app.pem")), encoding="utf-8")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                TeamConfig.load(path)
            path.chmod(0o600)
            alias = root / "alias.json"
            alias.symlink_to(path)
            with self.assertRaises(OSError):
                TeamConfig.load(alias)
            path.write_text('{"version": 1, "version": 1}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                TeamConfig.load(path)

    def test_never_enrolls_arbitrary_case_ref_repo_or_worker_command(self):
        for changes in ({"reviewed_issue": {"number": 1681, "github_id": 1234, "case_id": "other"}},
                        {"reviewed_issue": {"number": 999, "github_id": 1234, "case_id": "datasette-1681"}},
                        {"reviewed_issue": {"number": 1681, "github_id": 1234, "case_id": "datasette-1681"}},
                        {"repository_id": 45}, {"repository": "simonw/../datasette"},
                        {"repository_id": True}, {"worker_image_id": "example:latest"},
                        {"worker_command": ["anything"]}, {"operator_names": ["Alice"]},
                        {"operator_names": ["alice", "alice"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                TeamConfig.model_validate(example(Path("/private/app.pem"), **changes))
