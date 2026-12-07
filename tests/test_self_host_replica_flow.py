"""In-process QA replica tests. GitHub and the runner capture are simulated, never live."""
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from patchtrial.benchmark_verdict import SCHEMA as COMPARISON_SCHEMA, evaluate
from patchtrial.fixtures import digest
from patchtrial.issue_connect_replay import CASE, CASE_ID, ISSUE_ID, known_plan
from patchtrial.operators import Operators
from patchtrial.self_host_github import GitHubSource
from patchtrial.self_host_profile import REVIEWED_BASELINE_TREE, REVIEWED_REFERENCE_TREE
from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, TOOL
from patchtrial.web import create_app

ROOT = "/api/self-host"
REPO = "degenerateuser/patchtrial-e2e-qa"
URL = "https://github.com/" + REPO
GH = "https://api.github.com/repos/" + REPO
BASELINE = "7990067081bd25e8bb0d64d698b0be5b45284470"
CANDIDATE = "aa0af5cef57022b20669d57512406945d44e4f30"
BASE_BRANCH = "patchtrial-qa-baseline"
FIX_BRANCH = "patchtrial-qa-developer-fix"
REPO_ID, ISSUE_GITHUB_ID = 1482403090, 6773389717
INTAKE = {"repository_url": URL, "baseline": {"kind": "branch", "value": BASE_BRANCH},
          "bug": {"kind": "github_issue", "url": URL + "/issues/1"}}
FIXTURE_TEXT = "QA fixture body: plain data only, not a runner input."


def canonical_test_capture(archives):
    """Synthetic comparator fixture; no new MCP trace is claimed by this test."""
    plan = known_plan(dict(zip(("repository", "number", "github_id"), ISSUE_ID)))
    assert plan is not None
    expected = deepcopy(plan["expectations"])
    packet = {"schema": COMPARISON_SCHEMA, "case_id": CASE_ID, "baseline_commit": CASE.baseline,
              "reference_commit": CASE.reference, "seed_sha256": "1" * 64, "expectations": expected, "builds": {}}
    captures = {}
    for role, pin, outcome in (("baseline", CASE.baseline, "baseline"), ("reference", CASE.reference, "fixed")):
        calls = []
        rows = (expected["control"]["above_two"], expected[outcome]["above_three_point_five"], expected[outcome]["above_negative_two"])
        for label, threshold, ids in zip(CASE.steps, ("2", "3.5", "-2"), rows):
            calls.append({"step": label, "tool": TOOL, "bridge_http": 200, "app": {
                "method": "GET", "status": 200, "path": f"/readings/adjusted.json?value__gt={threshold}&_sort=id",
                "body": {"ok": True, "truncated": False, "next": None, "next_url": None,
                         "rows": [{"id": n} for n in ids]}}})
        packet["builds"][role] = {"commit": pin, "seed_sha256": packet["seed_sha256"],
                                  "control": expected["control"], "outcome": expected[outcome]}
        captures[role] = {"source_archive_sha256": archives[role], "state": {"sqlite_unchanged": True}, "calls": calls}
    return {"schema": "patchtrial-synapse-capture/v2", "case_id": CASE_ID, "fixture_sha256": plan["fixture_sha256"],
            "synapse_sha256": ARTIFACT_SHA256, "synapse_cli_version": SYNAPSE_VERSION, "captures": captures,
            "comparison": packet, "verdict": evaluate(packet)}


class QAReplicaConfigTests(unittest.TestCase):
    def test_enrollment_requires_two_distinct_private_lowercase_commit_pins(self):
        from patchtrial.self_host_replica import QAReplica
        for baseline, candidate in ((BASELINE, BASELINE), (BASELINE, CASE.reference), (CASE.baseline, CANDIDATE),
                                    (BASELINE[:12], CANDIDATE), (BASELINE, CANDIDATE.upper()), ("0" * 40, CANDIDATE)):
            with self.subTest(baseline=baseline, candidate=candidate), self.assertRaises(ValueError):
                QAReplica(baseline, candidate)
        qa = QAReplica(BASELINE, CANDIDATE)
        self.assertEqual((qa.baseline_commit, qa.candidate_commit), (BASELINE, CANDIDATE))

    def test_opt_in_requires_authenticated_source_and_staged_runtime(self):
        from patchtrial.self_host_api import SelfHostConfig
        from patchtrial.self_host_replica import QAReplica
        qa = QAReplica(BASELINE, CANDIDATE)
        with self.assertRaises(ValueError):
            SelfHostConfig(qa_replica=qa, runtime=AsyncMock())
        with self.assertRaises(ValueError):
            SelfHostConfig(qa_replica=qa, github=GitHubSource(mode="gh"))


class QAReplicaFlowTests(unittest.TestCase):
    def setUp(self):
        from patchtrial.self_host_replica import canonical_archive_hashes
        self.archives = canonical_archive_hashes()
        self.repo_id, self.issue_id, self.private = REPO_ID, ISSUE_GITHUB_ID, True
        self.baseline, self.candidate = BASELINE, CANDIDATE
        self.before_tree, self.after_tree = REVIEWED_BASELINE_TREE, REVIEWED_REFERENCE_TREE
        self.requests = []
        self.state = Path(self.enterContext(TemporaryDirectory(prefix="patchtrial-replica-test-")))
        self.github_token = self.enterContext(patch("patchtrial.self_host_github.installed_gh_token", new_callable=AsyncMock))
        self.github_token.return_value = "gho_fixture_only"
        self.guard = self.enterContext(patch("patchtrial.self_host_api.check_reviewed_runtime", new_callable=AsyncMock))
        self.guard.side_effect = lambda _: self.archives.copy()
        self.runner = AsyncMock(side_effect=lambda _: canonical_test_capture(self.archives))
        self.choose_model = self.enterContext(patch("patchtrial.self_host_model.choose", new_callable=AsyncMock))
        self.addCleanup(self.choose_model.assert_not_awaited)

    def branch(self, name, commit, tree):
        return {"name": name, "commit": {"sha": commit, "url": GH + "/commits/" + commit,
                "commit": {"tree": {"sha": tree, "url": GH + "/git/trees/" + tree}}}}

    def provider_get(self, request):
        self.requests.append((request.method, str(request.url)))
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers.get("Authorization"), "Bearer gho_fixture_only")
        result = {
            GH: {"id": self.repo_id, "full_name": REPO, "url": GH, "html_url": URL,
                 "private": self.private, "default_branch": "main"},
            GH + "/issues/1": {"id": self.issue_id, "number": 1, "state": "open", "title": "QA numeric filters",
                                "url": GH + "/issues/1", "html_url": URL + "/issues/1", "repository_url": GH,
                                "updated_at": "2026-12-07T06:00:00Z", "body": FIXTURE_TEXT},
            GH + "/branches/main": self.branch("main", self.baseline, self.before_tree),
            GH + "/branches/" + BASE_BRANCH: self.branch(BASE_BRANCH, self.baseline, self.before_tree),
            GH + "/branches/" + FIX_BRANCH: self.branch(FIX_BRANCH, self.candidate, self.after_tree),
        }
        self.assertIn(str(request.url), result)
        return httpx.Response(200, json=result[str(request.url)])

    @contextmanager
    def console(self, *, enabled=True):
        from patchtrial.self_host_api import SelfHostConfig
        from patchtrial.self_host_replica import QAReplica
        from patchtrial.self_host_profile import LocalSnapshot
        gh = GitHubSource(mode="gh", transport=httpx.MockTransport(self.provider_get))
        opt = {"qa_replica": QAReplica(BASELINE, CANDIDATE)} if enabled else {}
        config = SelfHostConfig(github=gh, runtime=self.runner, **opt,
                                snapshots={"public-fixture": LocalSnapshot(self.state, CASE.reference)})
        token = "1" * 64  # Fake local TestClient sign-in only.
        app = create_app(self_host=config, operators=Operators({"fixture": sha256(token.encode()).digest()}), state_dir=self.state)
        authorization = "Basic " + b64encode(f"fixture:{token}".encode()).decode()
        with TestClient(app, base_url="http://127.0.0.1:18775", headers={"Authorization": authorization}) as client:
            self.post(client, "/github-connect", {"repository_url": URL})
            yield client

    def post(self, client, route, body, code=200):
        reply = client.post(ROOT + route, json=body)
        self.assertEqual(reply.status_code, code, reply.text)
        return reply.json()

    def approve(self, client):
        proposed = self.post(client, "/intake", INTAKE)
        self.assertEqual(proposed["status"], "PROPOSED")
        approval = self.post(client, "/approve", {key: proposed[key] for key in ("proposal_id", "proposal_sha256")})
        return proposed, approval

    def candidate_request(self, approval, developer=None):
        return {key: approval[key] for key in ("approval_id", "approval_sha256")} | {
            "source": "developer", "developer": developer or {"kind": "github_branch", "branch": FIX_BRANCH}}

    def verify_request(self, approval, selection):
        return {key: approval[key] for key in ("approval_id", "approval_sha256")} | {
            key: selection[key] for key in ("candidate_id", "candidate_sha256")}

    def test_inactive_or_wrong_identity_and_source_remain_inert_drafts(self):
        with self.console(enabled=False) as client:
            self.assertEqual(self.post(client, "/intake", INTAKE)["status"], "NEEDS_RECIPE")
        with self.console() as client:
            for attribute, bad in (("repo_id", REPO_ID + 1), ("issue_id", ISSUE_GITHUB_ID + 1), ("private", False),
                                   ("baseline", "a" * 40), ("before_tree", REVIEWED_REFERENCE_TREE)):
                with self.subTest(attribute=attribute):
                    good = getattr(self, attribute)
                    setattr(self, attribute, bad)
                    result = self.post(client, "/intake", INTAKE, 409 if attribute == "repo_id" else 200)
                    if attribute != "repo_id":
                        self.assertEqual(result["status"], "NEEDS_RECIPE")
                        self.assertIsNone(result["proposal_id"])
                        self.assertIsNone(result["draft_id"])
                    setattr(self, attribute, good)
            pasted = INTAKE | {"bug": {"kind": "pasted", "title": "Numeric filters", "description": "Unexpected rows."}}
            self.assertEqual(self.post(client, "/intake", pasted)["status"], "NEEDS_RECIPE")
        self.guard.assert_not_awaited()
        self.runner.assert_not_awaited()

    def test_disconnected_or_reconnected_review_cannot_use_old_approval(self):
        with self.console() as client:
            self.post(client, "/github-connect/disconnect", {})
            count = len(self.requests)
            self.post(client, "/intake", INTAKE, 409)
            self.assertEqual(len(self.requests), count)
            self.post(client, "/github-connect", {"repository_url": URL})
            proposed = self.post(client, "/intake", INTAKE)
            self.assertEqual(proposed["status"], "PROPOSED")
            self.post(client, "/github-connect", {"repository_url": URL})
            self.post(client, "/approve", {key: proposed[key] for key in ("proposal_id", "proposal_sha256")}, 409)
        self.runner.assert_not_awaited()

    def test_same_tree_wrong_branch_commit_or_wrong_tree_does_not_get_token(self):
        with self.console() as client:
            _, approval = self.approve(client)
            self.assertEqual(approval["sources"]["developer"]["kinds"], ["github_branch"])
            request = self.candidate_request(approval)
            for sha, tree in (("a" * 40, REVIEWED_REFERENCE_TREE), (CASE.reference, REVIEWED_REFERENCE_TREE),
                              (CANDIDATE, REVIEWED_BASELINE_TREE)):
                self.candidate, self.after_tree = sha, tree
                picked = self.post(client, "/candidate", request)
                self.assertEqual(picked["status"], "NOT_REVIEWED")
                self.assertIsNone(picked["candidate_id"])
            local = {"kind": "local_snapshot", "snapshot_id": "public-fixture"}
            self.post(client, "/candidate", self.candidate_request(approval, local), 422)
        self.runner.assert_not_awaited()

    def test_replica_receipt_separates_approved_private_pins_from_canonical_capture(self):
        with self.console() as client:
            proposed, approval = self.approve(client)
            plan = proposed["plan"]
            self.assertEqual((plan["profile"], plan["baseline_commit"], plan["reference_commit"]),
                             ("datasette-1681-qa-replica", BASELINE, CANDIDATE))
            canonical = plan["runtime_comparison"]
            self.assertEqual(canonical["kind"], "canonical-upstream-tree-equivalent")
            self.assertEqual(canonical["baseline"], {"commit": CASE.baseline, "tree": REVIEWED_BASELINE_TREE,
                                                     "archive_sha256": self.archives["baseline"]})
            picked = self.post(client, "/candidate", self.candidate_request(approval))
            self.assertEqual(picked["candidate"]["commit"], CANDIDATE)
            self.runner.assert_not_awaited()
            request = self.verify_request(approval, picked)
            self.post(client, "/verify", request | {"candidate_sha256": "0" * 64}, 409)

            def check_dispatch(path):
                entries = list(path.glob("*-decision.json"))
                self.assertEqual(len(entries), 1)
                self.assertIn(CANDIDATE, entries[0].read_text())
                return canonical_test_capture(self.archives)

            self.runner.side_effect = check_dispatch
            result = self.post(client, "/verify", request)
            self.assertEqual((result["status"], result["mcp_calls"]), ("VERIFIED", 6))
            downloaded = client.get(ROOT + "/receipts/" + result["receipt_id"])
            self.assertEqual(downloaded.status_code, 200)
            self.assertEqual(result["receipt_sha256"], sha256(downloaded.content).hexdigest())
            receipt = downloaded.json()
            self.assertEqual(receipt["decision"]["commit"], CANDIDATE)
            self.assertEqual(receipt["decision"]["runtime_comparison_sha256"], digest(canonical))
            self.assertEqual(receipt["capture"]["comparison"]["reference_commit"], CASE.reference)
            self.assertEqual(receipt["source_archive_sha256"], self.archives)
            self.assertEqual(receipt["model_calls"], 0)
            self.assertNotIn(FIXTURE_TEXT, downloaded.text)
            self.assertNotIn("gho_fixture_only", downloaded.text)
            self.post(client, "/verify", request, 409)
        self.guard.assert_awaited_once()
        self.runner.assert_awaited_once()

    def test_preflight_archive_mismatch_blocks_runner_and_saves_hold(self):
        self.guard.side_effect = lambda _: self.archives | {"reference": "0" * 64}
        with self.console() as client:
            _, approval = self.approve(client)
            picked = self.post(client, "/candidate", self.candidate_request(approval))
            result = self.post(client, "/verify", self.verify_request(approval, picked))
            self.assertEqual((result["status"], result["mcp_calls"]), ("HOLD", None))
            record = client.get(ROOT + "/receipts/" + result["receipt_id"]).json()
            self.assertIsNone(record["capture"])
            self.assertIsNone(record["source_archive_sha256"])
        self.runner.assert_not_awaited()
