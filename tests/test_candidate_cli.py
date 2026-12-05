"""Prove the commit CLI against real Git objects, real Synapse calls, and SQLite."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

PROJECT = Path(__file__).resolve().parents[1]
SAMPLE = PROJECT / "sandbox_app"
GIT = ["/usr/bin/arch", "-arm64", "/usr/bin/git"] if sys.platform == "darwin" and os.uname().machine == "arm64" else ["git"]


class CandidateCliTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="patchtrial-candidate-test-")))
        self.repo = root / "sample"
        self.repo.mkdir()
        self.draft = root / "pr.md"
        self.git("init", "--quiet", "--template=", "--object-format=sha1", "-b", "baseline")
        for name in ("app.py", "activation.py"):
            (self.repo / name).write_bytes((SAMPLE / name).read_bytes())
        self.git("add", "--", "app.py", "activation.py")
        self.base = self.commit("Sample baseline")
        self.good = self.candidate((SAMPLE / "candidates/corrected.py").read_bytes(), "Restore provisioning")
        self.false_green = self.candidate((SAMPLE / "candidates/fake.py").read_bytes(), "No saved workspace")

    def git(self, *argv):
        result = subprocess.run([*GIT, "-c", "user.name=PatchTrial Test", "-c", "user.email=test@example.invalid",
                                 "-c", "commit.gpgsign=false", "-C", str(self.repo), *argv],
                                capture_output=True, text=True, timeout=10,
                                env={"PATH": os.defpath, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, message):
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def candidate(self, source, message):
        self.git("switch", "--quiet", "--detach", self.base)
        (self.repo / "activation.py").write_bytes(source)
        self.git("add", "--", "activation.py")
        return self.commit(message)

    def cli(self, action, sha, *, case="nova", extra=()):
        return subprocess.run([sys.executable, "-m", "patchtrial", "candidate", action, "--repo", str(self.repo),
                               "--base", self.base, "--candidate", sha, "--case", case, *extra],
                              cwd=PROJECT, text=True, capture_output=True, timeout=30)

    def review(self, sha, *, case="nova"):
        result = self.cli("review", sha, case=case)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def run_reviewed(self, sha, *, case="nova", draft=False):
        report = self.review(sha, case=case)
        arguments = ["--reviewed-sha256", report["review_sha256"]]
        if draft:
            arguments += ["--draft-pr", str(self.draft)]
        run = self.cli("verify", sha, case=case, extra=arguments)
        return run, json.loads(run.stdout)

    def test_review_reports_exact_commits_diff_and_expectation_without_replay(self):
        head = self.git("rev-parse", "HEAD")
        review = self.review(self.good)
        self.assertEqual(review["baseline_commit"], self.base)
        self.assertEqual(review["candidate_commit"], self.good)
        self.assertEqual(review["changed_path"], "activation.py")
        self.assertEqual(review["expected"]["activation_id"], "activation-nova")
        self.assertEqual(review["expected"]["workspace_count"], 1)
        self.assertIn("-    if retry_flag:", review["diff"])
        self.assertNotIn("runs", review)
        self.assertRegex(review["review_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("status", "--short"), "")
        for invalid in ("baseline", self.good[:12], " " + self.good, self.good.upper()):
            with self.subTest(invalid=invalid):
                rejected = self.cli("review", invalid)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("full lowercase", rejected.stderr)

    def test_different_commit_or_fixture_cannot_reuse_the_review_digest(self):
        digest = self.review(self.good)["review_sha256"]
        for sha, case in ((self.false_green, "nova"), (self.good, "quarry")):
            with self.subTest(sha=sha, case=case):
                rejected = self.cli("verify", sha, case=case, extra=("--reviewed-sha256", digest))
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("Reviewed digest does not match", rejected.stderr)
                self.assertEqual(rejected.stdout, "")

    def test_rejects_changes_to_app_shell_and_non_child_commits(self):
        (self.repo / "app.py").write_bytes((SAMPLE / "app.py").read_bytes() + b"\n# changed shell\n")
        self.git("add", "--", "app.py")
        unrelated = self.commit("Not a direct child")
        rejected = self.cli("review", unrelated)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("direct child", rejected.stderr)
        self.git("switch", "--quiet", "--detach", self.base)
        (self.repo / "app.py").write_bytes((SAMPLE / "app.py").read_bytes() + b"\n# changed shell\n")
        self.git("add", "--", "app.py")
        shell_change = self.commit("Outside reviewed handler")
        rejected = self.cli("review", shell_change)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("app.py must remain unchanged", rejected.stderr)

    def test_false_green_commit_is_rejected_and_creates_no_draft(self):
        run, result = self.run_reviewed(self.false_green, draft=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(result["status"], "REJECTED", result["notes"])
        self.assertEqual([row["verdict"] for row in result["runs"]], ["REPRODUCED", "REJECTED"])
        original, candidate = result["runs"]
        self.assertEqual(original["commit"], self.base)
        self.assertEqual(candidate["commit"], self.false_green)
        self.assertEqual(candidate["http_statuses"], [200, 200])
        self.assertEqual(candidate["state"]["workspace_count"], 0)
        self.assertFalse(self.draft.exists())

    def test_healthy_baseline_holds_without_executing_the_candidate(self):
        run, result = self.run_reviewed(self.good, case="control", draft=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(result["status"], "HOLD", result["notes"])
        self.assertEqual([row["verdict"] for row in result["runs"]], ["NOT_REPRODUCED"])
        self.assertFalse(self.draft.exists())

    def test_candidate_that_fixes_nova_but_breaks_the_healthy_flow_cannot_export(self):
        source = (SAMPLE / "candidates/corrected.py").read_bytes().replace(
            b"    db.execute(\n", b'    if not retry_flag:\n        return 500, {"error": "healthy-flow regression"}\n    db.execute(\n', 1)
        regressed = self.candidate(source, "Fix retry but break the healthy control")
        run, result = self.run_reviewed(regressed, draft=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(result["status"], "HOLD", result["notes"])
        self.assertEqual([row["verdict"] for row in result["runs"]], ["REPRODUCED", "HOLD"])
        self.assertEqual(result["runs"][1]["state"]["workspace_count"], 1)
        self.assertFalse(result["runs"][1]["control_passed"])
        self.assertFalse(self.draft.exists())

    def test_verified_commit_replays_exact_blobs_not_dirty_checkout_and_exports_draft(self):
        self.git("switch", "--quiet", "--detach", self.good)
        dirty = b"# An uncommitted edit must not execute.\n"
        (self.repo / "activation.py").write_bytes(dirty)
        run, result = self.run_reviewed(self.good, draft=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(result["status"], "VERIFIED", result["notes"])
        original, candidate = result["runs"]
        self.assertEqual([original["verdict"], candidate["verdict"]], ["REPRODUCED", "PASSED"])
        self.assertEqual(result["candidate_commit"], self.good)
        self.assertEqual([original["commit"], candidate["commit"]], [self.base, self.good])
        expected_build = hashlib.sha256(b"app.py\0" + (SAMPLE / "app.py").read_bytes() + b"\0activation.py\0"
                                        + (SAMPLE / "candidates/corrected.py").read_bytes() + b"\0").hexdigest()
        self.assertEqual(candidate["build_sha256"], expected_build)
        self.assertEqual(original["seed_sha256"], candidate["seed_sha256"])
        self.assertTrue(original["control_passed"] and candidate["control_passed"])
        self.assertEqual([len(row["tool_calls"]) for row in result["runs"]], [3, 3])
        self.assertEqual(candidate["http_statuses"], [200, 200])
        for observation in candidate["states_after_each_attempt"]:
            self.assertEqual([observation[k] for k in ("workspace_count", "active_count", "correct_owner_count")], [1, 1, 1])
        self.assertEqual((self.repo / "activation.py").read_bytes(), dirty)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.good)
        draft = self.draft.read_text(encoding="utf-8")
        self.assertIn(self.good, draft)
        self.assertIn(self.base, draft)
        self.assertIn("Synapse", draft)

    def test_preexisting_draft_is_not_overwritten(self):
        self.draft.write_text("operator notes", encoding="utf-8")
        reviewed = self.review(self.good)
        result = self.cli("verify", self.good, extra=("--reviewed-sha256", reviewed["review_sha256"],
                                                       "--draft-pr", str(self.draft)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(self.draft.read_text(encoding="utf-8"), "operator notes")
