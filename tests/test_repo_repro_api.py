"""In-process proofs of consent, baseline gating, bounded retries and receipt binding."""
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from patchtrial.fixtures import digest
from patchtrial.run_store import RunStore
from patchtrial.self_host_github import GitHubSource
from test_repo_repro import EDITABLE, FILES, PLAN, tar_bytes, trace

BASE = "/api/self-host/reproduction"
URL = "https://github.com/example/minilib"
REPO = "https://api.github.com/repos/example/minilib"
COMMIT = "1" * 40
ISSUE = {"id": 72, "number": 3, "title": "Double returns the wrong result", "body": "Double(3) returns 5, expected 6.",
         "updated_at": "2026-12-07T03:00:00Z", "state": "open", "url": REPO + "/issues/3", "repository_url": REPO,
         "html_url": URL + "/issues/3", "labels": [{"name": "bug"}]}
INPUT = {"repository_url": URL, "issue_url": URL + "/issues/3", "baseline_commit": COMMIT, "ordinary_functional": True}
PROVENANCE = {"provider": "codex", "request_sha256": "2" * 64, "response_sha256": "3" * 64}
IDENTITY = {"sandbox": "macos-seatbelt", "python": "3.14.6", "interpreter_sha256": "4" * 64,
            "runner_sha256": "5" * 64, "worker_sha256": "6" * 64, "synapse_sha256": "7" * 64}
PATCH = {"files": [{"path": EDITABLE[0], "content": "def double(value):\n    return value * 2\n"}], "reason": "Multiply instead of adding."}
NOOP = {"files": [{"path": EDITABLE[0], "content": FILES[EDITABLE[0]].decode()}], "reason": "No change."}


class ReproFlowTests(unittest.TestCase):
    def setUp(self):
        from patchtrial.repo_repro import Runtime, git_tree
        from patchtrial.repo_repro_api import reproduction_router

        self.issue = ISSUE.copy()
        self.requests = []
        directory = Path(self.enterContext(TemporaryDirectory(prefix="repro-route-fixture-")))
        files = tar_bytes(FILES)
        archive = directory / "source.tar"
        archive.write_bytes(files)
        self.tree = git_tree(FILES, {path: "100644" for path in FILES})
        runtime = Runtime("example/minilib", 3, COMMIT, self.tree, archive, sha256(files).hexdigest(), "src", EDITABLE)
        def fetch(request):
            self.requests.append(str(request.url))
            self.assertEqual(request.method, "GET")
            self.assertNotIn("authorization", request.headers)
            responses = {REPO: {"id": 41, "private": False, "default_branch": "main", "full_name": "example/minilib",
                                "html_url": URL, "url": REPO},
                         REPO + "/issues/3": self.issue,
                         REPO + "/git/commits/" + COMMIT: {"sha": COMMIT, "url": REPO + "/git/commits/" + COMMIT,
                                "tree": {"sha": self.tree, "url": REPO + "/git/trees/" + self.tree}}}
            return httpx.Response(200, json=responses[str(request.url)])
        source = GitHubSource(transport=httpx.MockTransport(fetch))
        self.replay = AsyncMock(side_effect=[trace(), trace(6)])
        self.plan = self.enterContext(patch("patchtrial.repo_repro_api.model_plan", new_callable=AsyncMock))
        self.plan.return_value = (PLAN, PROVENANCE)
        self.nova = self.enterContext(patch("patchtrial.repo_repro_api.model_patch", new_callable=AsyncMock))
        self.nova.return_value = (PATCH, PROVENANCE)
        self.enterContext(patch("patchtrial.repo_repro_api.self_host_model.available", return_value={"codex": True, "openai": False}))
        app = FastAPI()
        app.state.receipts = self.enterContext(RunStore(directory / "state").open())
        app.include_router(reproduction_router(runtime, github=source, runner=self.replay, driver=lambda: IDENTITY))
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:18777"))

    def post(self, route, payload, code=200):
        reply = self.client.post(BASE + route, json=payload)
        self.assertEqual(reply.status_code, code, reply.text)
        return reply.json()

    def propose(self):
        inspected = self.post("/inspect", INPUT)
        request = {"run_id": inspected["run_id"], "context_sha256": inspected["context_sha256"],
                   "provider": "codex", "consent": True}
        proposed = self.post("/plan", request)
        key = {"run_id": inspected["run_id"], "plan_sha256": proposed["plan_sha256"]}
        return inspected, proposed, key

    def stages(self):
        _, _, key = self.propose()
        baseline = self.post("/baseline", key | {"approve": True})
        verify = key | {"baseline_sha256": baseline["baseline_sha256"], "provider": "codex", "consent": True}
        return baseline, verify

    def test_complete_flow_freezes_exact_operation_and_records_trace_and_diff(self):
        inspected, proposed, key = self.propose()
        self.assertEqual(inspected["status"], "CONTEXT_READY")
        self.assertEqual(proposed["plan"], PLAN)
        self.replay.assert_not_awaited()
        self.post("/baseline", key | {"approve": False}, 422)
        self.post("/baseline", key | {"approve": True, "plan_sha256": "0" * 64}, 409)
        first = self.post("/baseline", key | {"approve": True})
        self.assertEqual(first["status"], "REPRODUCED")
        payload = key | {"baseline_sha256": first["baseline_sha256"], "provider": "codex", "consent": True}
        self.post("/nova", payload | {"baseline_sha256": "0" * 64}, 409)
        self.nova.assert_not_awaited()
        result = self.post("/nova", payload)
        self.assertEqual(result["status"], "VERIFIED")
        first_run, second_run = [call.args for call in self.replay.await_args_list]
        self.assertEqual(first_run[3], second_run[3])
        self.assertEqual(first_run[0]["tests/test_math.py"], second_run[0]["tests/test_math.py"])
        self.assertIn("+    return value * 2", result["attempts"][0]["files"][0]["diff"])
        download = self.client.get(f"{BASE}/receipts/{result['receipt_id']}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.headers["X-Receipt-SHA256"], result["receipt_sha256"])
        self.assertEqual(sha256(download.content).hexdigest(), result["receipt_sha256"])
        receipt = download.json()
        self.assertEqual(receipt["plan_sha256"], key["plan_sha256"])
        self.assertEqual(receipt["context"]["baseline_commit"], COMMIT)
        self.assertEqual(digest(receipt["context"]), receipt["context_sha256"])
        self.assertEqual(digest(receipt["plan"]), receipt["plan_sha256"])
        self.assertEqual(digest({"approval": receipt["baseline_approval"], "evidence": receipt["baseline"]}),
                         receipt["baseline_sha256"])
        self.assertEqual(receipt["baseline_sha256"], receipt["nova_consent"]["baseline_sha256"])
        self.assertEqual(receipt["context"]["tree"], self.tree)
        self.assertEqual(receipt["baseline"]["checks"][0]["actual"], 5)
        self.assertEqual(receipt["attempts"][0]["replay"]["checks"][0]["actual"], 6)
        self.post("/nova", payload, 409)

    def test_infrastructure_failure_never_unlocks_nova(self):
        self.replay.side_effect = [trace(infrastructure=True)]
        baseline, payload = self.stages()
        self.assertEqual(baseline["status"], "HOLD")
        self.assertEqual(baseline["baseline"]["checks"][0]["status"], "INFRASTRUCTURE_ERROR")
        self.assertIn("staged Python dependency", baseline["reason"])
        self.post("/nova", payload, 409)
        self.nova.assert_not_awaited()

    @unittest.skipUnless(sys.platform == "darwin", "requires native macOS Seatbelt")
    def test_synapse_transport_failure_journals_hold_and_never_unlocks_nova(self):
        from patchtrial import repo_repro_runner as runner

        self.replay.side_effect = runner.replay
        stopped = ExceptionGroup("MCP bridge stopped", [OSError("unavailable")])
        with patch.object(runner, "capture_steps", new=AsyncMock(side_effect=stopped)):
            baseline, payload = self.stages()
        self.assertEqual(baseline["status"], "HOLD")
        self.assertEqual(baseline["baseline"], {"qualified": False, "checks": [], "synapse": None})
        self.assertIn("Synapse", baseline["reason"])
        receipt = self.client.get(f"{BASE}/receipts/{baseline['receipt_id']}")
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt.json()["status"], "HOLD")
        self.assertEqual(sha256(receipt.content).hexdigest(), baseline["receipt_sha256"])
        self.post("/nova", payload, 409)
        self.nova.assert_not_awaited()

    def test_unrelated_baseline_mismatch_does_not_count(self):
        self.replay.side_effect = [trace(0)]
        baseline, payload = self.stages()
        self.assertEqual(baseline["status"], "HOLD")
        self.post("/nova", payload, 409)
        self.nova.assert_not_awaited()

    def test_control_revision_keeps_the_reported_case_and_requires_fresh_approval(self):
        self.replay.side_effect = [trace(5, 3), trace(5, 8), trace(6, 8)]
        baseline, payload = self.stages()
        self.assertEqual(baseline["status"], "HOLD")
        self.assertTrue(baseline["can_revise_control"])
        self.post("/nova", payload, 409)
        self.post("/replan", payload | {"consent": False}, 422)
        self.post("/replan", payload | {"baseline_sha256": "0" * 64}, 409)
        control = PLAN["checks"][1] | {"input": {"args": [4], "kwargs": {}}, "expected": 8}
        revised = PLAN | {"checks": [PLAN["checks"][0], control]}
        self.plan.return_value = (revised | {"checks": [PLAN["checks"][0] | {"expected": 7}, control]}, PROVENANCE)
        self.post("/replan", payload, 422)
        self.plan.return_value = (PLAN | {"checks": [PLAN["checks"][0], PLAN["checks"][1] | {"expected": 3}]}, PROVENANCE)
        self.post("/replan", payload, 422)
        self.plan.return_value = (revised, PROVENANCE)
        replacement = self.post("/replan", payload)
        self.assertEqual(replacement["plan"], revised)
        self.assertEqual(self.plan.await_args.kwargs["control_feedback"]["observed_checks"][1]["actual"], 3)
        self.assertEqual(replacement["control_revision"]["previous_baseline_sha256"], payload["baseline_sha256"])
        self.post("/nova", payload | {"plan_sha256": replacement["plan_sha256"]}, 409)
        self.assertEqual(self.replay.await_count, 1)
        fresh = {"run_id": payload["run_id"], "plan_sha256": replacement["plan_sha256"]}
        new_baseline = self.post("/baseline", fresh | {"approve": True})
        self.assertEqual(new_baseline["status"], "REPRODUCED")
        result = self.post("/nova", payload | fresh | {"baseline_sha256": new_baseline["baseline_sha256"]})
        self.assertEqual(result["status"], "VERIFIED")
        earlier = self.client.get(f"{BASE}/receipts/{baseline['receipt_id']}")
        self.assertEqual(earlier.json()["status"], "HOLD")
        self.assertEqual(sha256(earlier.content).hexdigest(), baseline["receipt_sha256"])

    def test_noop_rejected_then_one_repair_with_reported_rejection(self):
        self.nova.side_effect = [(NOOP, PROVENANCE), (PATCH, PROVENANCE)]
        _, payload = self.stages()
        result = self.post("/nova", payload)
        self.assertEqual([attempt["status"] for attempt in result["attempts"]], ["REJECTED", "VERIFIED"])
        self.assertIsNone(result["attempts"][0]["replay"])
        self.assertIn("no-op", self.nova.await_args_list[1].args[-1]["reason"])
        self.assertEqual(self.replay.await_count, 2)
        self.assertEqual(self.nova.await_count, 2)

    def test_retry_uses_observations_and_fresh_original(self):
        broken = {"files": [{"path": EDITABLE[0], "content": "def double(value):\n    return 0\n"}], "reason": "Try a change."}
        self.nova.side_effect = [(broken, PROVENANCE), (PATCH, PROVENANCE)]
        self.replay.side_effect = [trace(), trace(0, 0), trace(6)]
        _, payload = self.stages()
        result = self.post("/nova", payload)
        self.assertEqual([attempt["status"] for attempt in result["attempts"]], ["HOLD", "VERIFIED"])
        second = self.nova.await_args_list[1].args
        self.assertEqual(second[2][EDITABLE[0]], FILES[EDITABLE[0]])
        self.assertEqual([row["actual"] for row in second[-1]["checks"]], [0, 0])
        failed = result["attempts"][0]
        self.assertEqual(second[-1]["checks"], failed["replay"]["checks"])
        self.assertEqual(second[-1]["files"], failed["files"])
        self.assertIn("+    return 0", second[-1]["files"][0]["diff"])
        self.assertEqual(len({digest(call.args[3]) for call in self.replay.await_args_list}), 1)

    def test_unconfigured_provider_cannot_be_called(self):
        inspected = self.post("/inspect", INPUT)
        payload = {"run_id": inspected["run_id"], "context_sha256": inspected["context_sha256"],
                   "provider": "openai", "consent": True}
        self.post("/plan", payload, 503)
        self.post("/plan", payload | {"provider": "codex", "consent": False}, 422)
        self.plan.assert_not_awaited()

    def test_nonfunctional_or_unenrolled_intake_never_runs_or_sends_model_data(self):
        self.post("/inspect", INPUT | {"baseline_commit": "7" * 40}, 422)
        self.assertEqual(self.requests, [])
        self.issue = self.issue | {"labels": [{"name": "security"}]}
        self.post("/inspect", INPUT, 422)
        self.replay.assert_not_awaited()
        self.plan.assert_not_awaited()
        self.nova.assert_not_awaited()
