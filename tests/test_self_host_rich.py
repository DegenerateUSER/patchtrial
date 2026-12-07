"""The unified Rich review only dispatches the current, approved plan."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from patchtrial import rich_review
from patchtrial.self_host_api import SelfHostConfig
from patchtrial.self_host_github import GitHubSource
from patchtrial.web import create_app


BASE = "/api/self-host"
REPOSITORY = "https://github.com/Textualize/rich"
INTAKE = {
    "repository_url": REPOSITORY,
    "baseline": {"kind": "commit", "value": rich_review.BASE_SHA},
    "bug": {"kind": "github_issue", "url": rich_review.ISSUE_URL},
}
BASELINE = {"commit": rich_review.BASE_SHA, "tree": rich_review.BASE_TREE}
FIX = {"commit": "a" * 40, "tree": "b" * 40}


class SelfHostRichTests(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(TemporaryDirectory()))
        self.client = self.enterContext(TestClient(
            create_app(self_host=SelfHostConfig(), state_dir=state), base_url="http://127.0.0.1"
        ))
        self.enterContext(patch.object(
            rich_review.Runtime, "configured", side_effect=lambda scratch=None:
            rich_review.Runtime(state, state, state, scratch)
        ))
        self.enterContext(patch.object(GitHubSource, "repository", return_value={
            "id": 220809393, "repository": "textualize/rich", "private": False,
        }))
        self.revision = self.enterContext(patch.object(
            GitHubSource, "revision", side_effect=lambda repo, kind, value: BASELINE if kind == "commit" else FIX
        ))
        self.issue = self.enterContext(patch.object(GitHubSource, "issue", return_value={
            "github_id": 6362471238, "number": 4260, "repository": "textualize/rich",
            "url": rich_review.ISSUE_URL, "state": "open", "updated_at": "2026-12-01T00:00:00Z",
        }))
        self.prepare = self.enterContext(patch.object(rich_review, "prepare", new_callable=AsyncMock))
        self.prepare.return_value = {"lock": {"cases": {}}, "baseline": {"passed": 21}}
        self.branch = self.enterContext(patch.object(rich_review, "developer_branch", return_value="fixed source"))
        self.verify = self.enterContext(patch.object(rich_review, "verify_developer", new_callable=AsyncMock))
        self.verify.return_value = {"status": "VERIFIED"}

    def post(self, path, body, expected=200):
        result = self.client.post(BASE + path, json=body)
        self.assertEqual(result.status_code, expected, result.text)
        return result.json()

    def test_current_plan_and_exact_branch_identity_are_required(self):
        draft = self.post("/intake", INTAKE)
        self.assertEqual(draft["status"], "RICH_READY")
        tokens = {key: draft[key] for key in ("draft_id", "draft_sha256")}
        self.post("/rich/plan", tokens | {"provider": "codex", "consent": False}, 422)
        self.prepare.assert_not_awaited()

        plan = self.post("/rich/plan", tokens)
        payload = {key: plan[key] for key in ("plan_id", "plan_sha256")} | {
            "candidate": {"source": "developer", "developer": {"kind": "github_branch", "branch": "fix/table"}},
        }
        self.post("/rich/run", payload | {"plan_sha256": "0" * 64}, 409)
        self.branch.assert_not_called()
        response = self.post("/rich/run", payload)
        self.revision.assert_awaited_with("textualize/rich", "branch", "fix/table")
        self.assertEqual(self.branch.call_args.args[1], FIX)
        self.assertEqual(self.verify.await_args.args[2:], ("fixed source", {
            "kind": "github_branch", "branch": "fix/table", **FIX,
        }))
        receipt = response["receipt"]
        self.assertEqual(receipt["intake"]["approved_plan_sha256"], plan["plan_sha256"])
        self.assertFalse(receipt["intake"]["model_consent"])
        self.issue.return_value = self.issue.return_value | {"github_id": 99}
        self.assertEqual(self.post("/intake", INTAKE)["status"], "NEEDS_RECIPE")
        self.post("/rich/run", payload, 409)
        self.verify.assert_awaited_once()
