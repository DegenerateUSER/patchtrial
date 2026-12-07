"""Router boundary tests: HTTP runs in-process; GitHub and runner are simulated."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from patchtrial.issue_connect_replay import CASE
from patchtrial.web import create_app
from test_self_host_github import API, BRANCH, ISSUE, OBJECT, REPO, REPOSITORY, TREE, URL

BASE = "/api/self-host"
PARENT, FIX = CASE.baseline, CASE.reference
FIX_TREE = "afe9e9c9884dbfbc750784fa70c9941d0e4f58b8"
INTAKE = {"repository_url": URL, "baseline": {"kind": "commit", "value": PARENT},
          "bug": {"kind": "github_issue", "url": URL + "/issues/1681"}}


class SelfHostTests(unittest.TestCase):
    def setUp(self):
        from patchtrial.self_host_api import SelfHostConfig
        from patchtrial.self_host_github import GitHubSource
        from patchtrial.self_host_profile import LocalSnapshot

        self.requests = []
        self.issue = ISSUE
        self.commit, self.tree = FIX, FIX_TREE
        self.parent_tree = TREE
        self.runner = AsyncMock(side_effect=ValueError("internal source path must not be returned"))
        self.guard = self.enterContext(patch("patchtrial.self_host_api.check_reviewed_runtime", new_callable=AsyncMock))
        self.guard.return_value = {"baseline": "a" * 64, "reference": "b" * 64}
        self.snapshot = self.enterContext(patch("patchtrial.self_host_api.resolve_snapshot", new_callable=AsyncMock))
        self.snapshot.return_value = {"commit": FIX, "tree": FIX_TREE}
        self.state = Path(self.enterContext(TemporaryDirectory()))

        def get(request):
            self.requests.append((request.method, str(request.url)))
            replies = {API: REPOSITORY, API + "/issues/1681": self.issue,
                       API + "/git/commits/" + PARENT: OBJECT | {"tree": {"sha": self.parent_tree, "url": API + "/git/trees/" + self.parent_tree}},
                       API + "/branches/fix%2Ffilters": self.branch(),
                       API + "/branches/baseline": BRANCH | {"name": "baseline"}}
            self.assertEqual(request.method, "GET")
            self.assertIn(str(request.url), replies)
            return httpx.Response(200, json=replies[str(request.url)])

        config = SelfHostConfig(github=GitHubSource(transport=httpx.MockTransport(get)), runtime=self.runner,
                                snapshots={"datasette-review": LocalSnapshot(self.state, FIX)})
        self.client = self.enterContext(TestClient(create_app(self_host=config, state_dir=self.state),
                                                   base_url="http://127.0.0.1:18774"))

    def branch(self):
        return BRANCH | {"commit": {"sha": self.commit, "url": API + "/commits/" + self.commit,
                                     "commit": {"tree": {"sha": self.tree, "url": API + "/git/trees/" + self.tree}}}}

    def post(self, route, body, code=200):
        reply = self.client.post(BASE + route, json=body)
        self.assertEqual(reply.status_code, code, reply.text)
        return reply.json()

    def approve(self, body=INTAKE):
        proposed = self.post("/intake", body)
        self.assertEqual(proposed["status"], "PROPOSED")
        self.assertEqual(proposed["baseline"]["tree"], TREE)
        return self.post("/approve", {key: proposed[key] for key in ("proposal_id", "proposal_sha256")})

    def choose(self, approval, developer=None, code=200):
        keys = {key: approval[key] for key in ("approval_id", "approval_sha256")}
        return self.post("/candidate", keys | {"source": "developer", "developer": developer or
                         {"kind": "github_branch", "branch": "fix/filters"}}, code)

    def verify(self, approval, candidate, code=200):
        keys = {key: approval[key] for key in ("approval_id", "approval_sha256")}
        return self.post("/verify", keys | {key: candidate[key] for key in ("candidate_id", "candidate_sha256")}, code)

    def test_opt_in_and_github_bound_approval_consumed_before_runner(self):
        with TestClient(create_app(), base_url="http://127.0.0.1:18774") as disabled:
            self.assertEqual(disabled.get(BASE).status_code, 404)
        info = self.client.get(BASE).json()
        self.assertEqual(info["local_snapshots"], [{"id": "datasette-review"}])
        self.assertFalse(info["model"]["available"])
        approved = self.approve()
        self.assertEqual(approved["sources"]["developer"]["kinds"], ["github_branch", "local_snapshot"])
        candidate = self.choose(approved)
        self.assertEqual(candidate["status"], "READY_FOR_VERIFICATION")
        self.assertEqual(candidate["candidate"]["commit"], FIX)
        self.assertEqual(candidate["candidate"]["tree"], FIX_TREE)
        self.runner.assert_not_awaited()
        self.verify(approved, candidate | {"candidate_sha256": "f" * 64}, 409)
        self.guard.assert_not_awaited()
        self.runner.assert_not_awaited()
        result = self.verify(approved, candidate)
        self.assertEqual((result["status"], result["mcp_calls"]), ("HOLD", None))
        raw = self.client.get(BASE + "/receipts/" + result["receipt_id"])
        self.assertEqual(raw.status_code, 200)
        self.assertEqual(raw.headers["X-Receipt-SHA256"], result["receipt_sha256"])
        self.assertEqual(sha256(raw.content).hexdigest(), result["receipt_sha256"])
        receipt = raw.json()
        self.assertEqual(receipt["decision"]["candidate_sha256"], candidate["candidate_sha256"])
        self.assertEqual(receipt["candidate"]["candidate"]["tree"], FIX_TREE)
        self.assertNotIn("must not be returned", raw.text)
        self.assertNotIn(str(self.state), raw.text)
        self.assertNotIn(ISSUE["body"], raw.text)
        self.verify(approved, candidate, 409)
        self.guard.assert_awaited_once()
        self.runner.assert_awaited_once()

    def test_mismatch_and_paste_cannot_approve_or_reach_runtime(self):
        self.post("/intake", INTAKE | {"bug": {"kind": "github_issue", "url": URL.replace(REPO, "other/repo") + "/issues/1681"}}, 422)
        self.assertEqual(self.requests, [])
        draft = self.post("/intake", INTAKE | {"bug": {"kind": "pasted", "title": "Unexpected rows", "description": "Render this as text, only."}})
        self.assertEqual(draft["status"], "NEEDS_RECIPE")
        self.assertEqual(draft["bug"]["description"], "Render this as text, only.")
        self.assertIsNone(draft["plan"])
        self.assertIsNone(draft["proposal_id"])
        self.post("/approve", {"proposal_id": "0" * 32, "proposal_sha256": "0" * 64}, 409)
        self.runner.assert_not_awaited()
        self.assertFalse(any("/issues/" in url for _, url in self.requests))

    def test_model_can_match_only_one_reviewed_plan_after_consent(self):
        title, description = "Unexpected rows", "A decimal filter returns no rows."
        draft = self.post("/intake", INTAKE | {"bug": {"kind": "pasted", "title": title, "description": description}})
        token = {key: draft[key] for key in ("draft_id", "draft_sha256")}
        output = {"provider": "openai", "choice": "numeric_comparison", "request_sha256": "a" * 64, "response_sha256": "b" * 64}
        with patch("patchtrial.self_host_model.choose", return_value=output) as choose:
            self.post("/draft-plan", token | {"provider": "openai", "consent": False}, 422)
            choose.assert_not_awaited()
            suggested = self.post("/draft-plan", token | {"provider": "openai", "consent": True})
            choose.assert_awaited_once()
            self.assertIn(description, choose.await_args.args[1])
            self.assertEqual(set(choose.await_args.args[2]), {"numeric_comparison", "no_matching_recipe"})
            self.post("/draft-plan", token | {"provider": "openai", "consent": True}, 409)
        self.assertEqual(suggested["status"], "PROPOSED")
        self.runner.assert_not_awaited()
        approval = self.post("/approve", {key: suggested[key] for key in ("proposal_id", "proposal_sha256")})
        candidate = self.choose(approval)
        result = self.verify(approval, candidate)
        recorded = self.client.get(BASE + "/receipts/" + result["receipt_id"])
        proposal = recorded.json()["approval"]["proposal"]
        self.assertEqual(proposal["plan_assistance"], output)
        self.assertNotIn(description, recorded.text)
        self.assertEqual(recorded.json()["model_calls"], 1)

    def test_unreviewed_issue_or_wrong_baseline_tree_is_draft(self):
        self.issue = ISSUE | {"id": 123}
        self.assertEqual(self.post("/intake", INTAKE)["status"], "NEEDS_RECIPE")
        self.issue = ISSUE
        self.parent_tree = "0" * 40
        self.assertEqual(self.post("/intake", INTAKE)["status"], "NEEDS_RECIPE")
        self.runner.assert_not_awaited()

    def test_candidate_reselection_revokes_previous_authority_and_local_is_id_only(self):
        approval = self.approve()
        old = self.choose(approval)
        self.commit, self.tree = "2" * 40, "3" * 40
        unreviewed = self.choose(approval)
        self.assertEqual(unreviewed["status"], "NOT_REVIEWED")
        self.assertIsNone(unreviewed["candidate_id"])
        self.verify(approval, old, 409)
        self.choose(approval, {"kind": "local_snapshot", "snapshot_id": "../outside"}, 422)
        self.choose(approval, {"kind": "local_snapshot", "snapshot_id": "unlisted"}, 404)
        self.snapshot.assert_not_awaited()
        local = self.choose(approval, {"kind": "local_snapshot", "snapshot_id": "datasette-review"})
        self.assertEqual(local["candidate"]["snapshot_id"], "datasette-review")
        self.assertEqual(local["status"], "READY_FOR_VERIFICATION")
        self.assertIsNone(local["candidate"]["branch"])
        self.assertNotIn(str(self.state), str(local))
        self.post("/intake", INTAKE)
        self.verify(approval, local, 409)
        self.runner.assert_not_awaited()

    def test_same_baseline_rejected_without_candidate_fetch(self):
        approval = self.approve(INTAKE | {"baseline": {"kind": "branch", "value": "baseline"}})
        count = len(self.requests)
        self.choose(approval, {"kind": "github_branch", "branch": "baseline"}, 422)
        self.assertEqual(len(self.requests), count)
        self.commit, self.tree = PARENT, TREE
        self.choose(approval, code=422)
        self.runner.assert_not_awaited()

    def test_runtime_pins_fail_before_any_runner_call(self):
        approval = self.approve()
        selected = self.choose(approval)
        self.guard.side_effect = ValueError("private runtime path")
        result = self.verify(approval, selected)
        self.assertEqual(result["status"], "HOLD")
        self.assertIsNone(result["mcp_calls"])
        self.assertNotIn("private runtime path", result["reason"])
        self.runner.assert_not_awaited()
        self.verify(approval, selected, 409)

    def test_cross_origin_is_denied_before_github(self):
        reply = self.client.post(BASE + "/intake", json=INTAKE, headers={"Origin": "https://other.example.test"})
        self.assertEqual(reply.status_code, 403)
        self.assertEqual(self.requests, [])
