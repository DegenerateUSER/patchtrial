"""The team API binds a reviewed functional observation to a named approval."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from patchtrial import team_worker
from patchtrial.operators import Operators, create_operator_file
from patchtrial.team_api import TeamService
from patchtrial.team_config import TeamConfig
from patchtrial.team_github import SourceRateLimited, SourceUnavailable
from patchtrial.web import create_app

from test_team_config import example
from test_team_worker import sample_envelope

API = "/api/team"
BASE_URL = "http://127.0.0.1:8765"
IMAGE = "sha256:" + "a" * 64
ISSUE = {"number": 1681, "id": 1177101697, "title": "Check decimal filters (literal metadata)", "state": "closed",
         "url": "https://github.com/simonw/datasette/issues/1681", "updated_at": "2026-01-01T01:00:00Z"}


class Source:
    def __init__(self):
        self.issue: dict | None = dict(ISSUE)
        self.issues = []
        self.more = False
        self.error: Exception | None = None
        self.list_calls = []
        self.get_calls = []

    async def list_issues(self, page):
        self.list_calls.append(page)
        if self.error is not None:
            raise self.error
        return self.issues, self.more

    async def get_issue(self, number):
        self.get_calls.append(number)
        return self.issue if self.issue is not None and number == self.issue["number"] else None


class Worker:
    """Test boundary: only normalized functional observations, never an isolation claim."""
    def __init__(self):
        self.ready = True
        self.calls = []
        self.observation: dict | None = None
        self.error: Exception | None = None
        self.entered = Event()
        self.continue_job = Event()
        self.continue_job.set()

    def status(self):
        return {"status": "READY" if self.ready else "UNAVAILABLE", "reason": None if self.ready else "HOST_UNSUPPORTED"}

    def observe(self, run_id, stop):
        self.calls.append(run_id)
        self.entered.set()
        if not self.continue_job.wait(3):
            raise RuntimeError("Test boundary was not released")
        if self.error is not None:
            raise self.error
        return self.observation


class TeamApiTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.root = Path(folder)
        self.state = self.root / "state"
        auth = self.root / "operators.json"
        creds = create_operator_file(auth, ("alice", "bob", "outsider"))
        self.users = Operators.load(auth)
        self.alice, self.bob, self.outsider = ((name, creds[name]) for name in ("alice", "bob", "outsider"))
        self.config = TeamConfig.model_validate(example(self.root / "app.pem", operator_names=["alice", "bob"],
                                                        worker_image_id=IMAGE))
        self.source, self.worker = Source(), Worker()

    def client(self, team=True, **options):
        service = TeamService(self.config, source=self.source, worker=self.worker) if team else None
        return TestClient(create_app(state_dir=self.state, operators=self.users, team=service), base_url=BASE_URL, **options)

    def select(self, client, actor=None):
        response = client.post(API + "/proposals", json={"issue_number": 1681}, auth=actor or self.alice)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def approve(self, client, proposal, actor=None):
        response = client.post(API + "/approvals", json={
            k: proposal[k] for k in ("proposal_id", "proposal_sha256")
        }, auth=actor or self.alice)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_team_off_and_team_membership_before_source_access(self):
        with self.client(team=False) as client:
            self.assertEqual(client.get(API, auth=self.alice).status_code, 404)
            self.assertEqual(client.get("/api/cases", auth=self.alice).status_code, 200)
        with self.client() as client:
            self.assertEqual(client.get(API + "/issues").status_code, 401)
            self.assertEqual(client.get(API + "/issues", auth=self.outsider).status_code, 403)
            self.assertEqual(client.get(API, auth=self.alice).json()["worker"]["status"], "READY")
        self.assertEqual(self.source.list_calls, [])

    def test_empty_metadata_only_pages_and_rate_limits_are_distinct(self):
        with self.client() as client:
            data = client.get(API + "/issues", auth=self.alice).json()
            self.assertEqual(data, {"repository": "simonw/datasette", "issues": [], "page": 1, "has_more": False})
            self.source.issues = [ISSUE, {**ISSUE, "number": 18, "id": 123, "url": "https://github.com/simonw/datasette/issues/18"}]
            self.source.more = True
            data = client.get(API + "/issues?page=2", auth=self.alice).json()
            self.assertTrue(data["has_more"])
            self.assertEqual([i["eligibility"] for i in data["issues"]], ["CURATED", "METADATA_ONLY"])
            self.assertEqual(client.get(API + "/issues?page=11", auth=self.alice).status_code, 422)
            self.source.error = SourceRateLimited(23)
            limited = client.get(API + "/issues", auth=self.alice)
            self.assertEqual((limited.status_code, limited.headers["Retry-After"]), (429, "23"))
            self.source.error = SourceUnavailable()
            self.assertEqual(client.get(API + "/issues", auth=self.alice).status_code, 503)
        self.assertEqual(self.source.list_calls, [1, 2, 1, 1])

    def test_explicit_selection_requires_exact_issue_identity_and_worker_availability(self):
        with self.client() as client:
            self.assertEqual(client.post(API + "/proposals", json={"issue_number": 27}, auth=self.alice).status_code, 409)
            self.source.issue = None
            self.assertEqual(client.post(API + "/proposals", json={"issue_number": 1681}, auth=self.alice).status_code, 404)
            self.source.issue = {**ISSUE, "id": 3241}
            self.assertEqual(client.post(API + "/proposals", json={"issue_number": 1681}, auth=self.alice).status_code, 409)
            self.source.issue = dict(ISSUE)
            proposal = self.select(client)
            self.assertEqual(proposal["source"]["title"], ISSUE["title"])
            self.assertIn("baseline_commit", proposal["review"])
            self.assertIn("reference_commit", proposal["review"])
            payload = {k: proposal[k] for k in ("proposal_id", "proposal_sha256")}
            self.assertEqual(client.post(API + "/approvals", json=payload, auth=self.bob).status_code, 409)
            self.assertEqual(client.post(API + "/approvals", json={**payload, "proposal_sha256": "0" * 64}, auth=self.alice).status_code, 409)
            self.assertEqual(client.post(API + "/approvals", json=payload, auth=self.alice,
                                         headers={"Origin": "https://foreign.invalid"}).status_code, 403)
            self.worker.ready = False
            self.assertEqual(client.post(API + "/approvals", json=payload, auth=self.alice).status_code, 503)
            self.assertEqual(client.get(API + "/approvals/recent", auth=self.alice).json()["approvals"], [])
        self.assertEqual(self.worker.calls, [])

    def test_worker_fault_does_not_publish_success_and_approval_stays_consumed(self):
        self.worker.error = team_worker.WorkerError("TEST_WORKER_FAULT")
        with self.client() as client:
            approval = self.approve(client, self.select(client))
            payload = {"approval_id": approval["approval_id"]}
            self.assertEqual(client.post(API + "/trials", json=payload, auth=self.bob).status_code, 409)
            failure = client.post(API + "/trials", json=payload, auth=self.alice)
            self.assertEqual(failure.status_code, 503, failure.text)
            [run] = client.get(API + "/runs", auth=self.alice).json()["runs"]
            self.assertEqual(run["status"], "INTERRUPTED")
            self.assertEqual(run["issue_number"], 1681)
            route = API + f"/runs/{run['run_id']}/download"
            receipt = client.get(route, auth=self.alice)
            self.assertEqual(receipt.status_code, 200)
            self.assertIsNone(receipt.json()["result"])
            self.assertEqual(receipt.json()["approval"]["operator"], "alice")
            self.assertEqual(receipt.headers["X-Receipt-SHA256"], sha256(receipt.content).hexdigest())
            self.assertEqual(client.post(API + "/trials", json=payload, auth=self.alice).status_code, 409)
            self.assertEqual(client.get(f"/api/runs/{run['run_id']}", auth=self.alice).status_code, 404)
        with self.client() as restarted:
            self.assertEqual(restarted.get(route, auth=self.alice).content, receipt.content)
            self.assertEqual(restarted.post(API + "/trials", json=payload, auth=self.alice).status_code, 409)
            [audit] = restarted.get(API + "/approvals/recent", auth=self.bob).json()["approvals"]
            self.assertEqual(audit["consumed_run_id"], run["run_id"])
        self.assertEqual(self.worker.calls, [run["run_id"]])

    def test_unapproved_arbitrary_arguments_never_reach_worker(self):
        with self.client() as client:
            self.assertEqual(client.post(API + "/trials", json={"approval_id": "a" * 32}, auth=self.alice).status_code, 409)
            self.assertEqual(client.post(API + "/proposals", json={"issue_number": 1681, "refs": ["main"]},
                                         auth=self.alice).status_code, 422)
            self.assertEqual(client.post(API + "/trials", json={"approval_id": "a" * 32, "script": "x"},
                                         auth=self.alice).status_code, 422)
        self.assertEqual(self.worker.calls, [])
        self.assertEqual(self.source.get_calls, [])

    def test_durable_verification_then_false_green_holds(self):
        self.worker.observation = sample_envelope()
        with self.client() as client:
            proposal = self.select(client)
            approved = self.approve(client, proposal)
            replay = {"approval_id": approved["approval_id"]}
            succeeded = client.post(API + "/trials", json=replay, auth=self.alice)
            self.assertEqual(succeeded.status_code, 200, succeeded.text)
            verified = succeeded.json()
            self.assertEqual(verified["status"], "VERIFIED")
            self.assertTrue(all(verified["checks"].values()))
            self.assertEqual(client.post(API + "/trials", json=replay, auth=self.alice).status_code, 409)
            route = API + f"/runs/{verified['run_id']}/download"
            downloaded = client.get(route, auth=self.alice)
            self.assertEqual(downloaded.status_code, 200)
            receipt = downloaded.json()
            self.assertEqual(receipt["approval"]["proposal_sha256"], proposal["proposal_sha256"])
            self.assertEqual(receipt["review"], proposal["review"])
            self.assertEqual(receipt["source"], proposal["source"])
            self.assertEqual(downloaded.headers["X-Receipt-SHA256"], sha256(downloaded.content).hexdigest())
            self.assertEqual(receipt["result"]["status"], "VERIFIED")

            packet = sample_envelope()
            packet["verdict"] = {"verdict": "VERIFIED"}
            packet["captures"]["reference"]["calls"][2]["app"]["body"]["rows"].pop()
            self.worker.observation = packet
            approved = self.approve(client, self.select(client))
            response = client.post(API + "/trials", json={"approval_id": approved["approval_id"]}, auth=self.alice)
            self.assertEqual(response.status_code, 200, response.text)
            hold = response.json()
            self.assertEqual((hold["status"], hold["reason"]), ("HOLD", "REFERENCE_OUTCOME_MISMATCH"))
            self.assertFalse(hold["checks"]["reference_matches"])
        with self.client() as restarted:
            self.assertEqual(restarted.get(route, auth=self.alice).content, downloaded.content)
            self.assertEqual(restarted.get(API + "/runs", auth=self.alice).json()["runs"][0]["status"], "HOLD")

    def test_busy_slot_and_real_commit_failure_fail_closed_until_restart(self):
        self.worker.observation = sample_envelope()
        self.worker.continue_job.clear()
        db = self.state / "team" / "runs.sqlite3"
        with self.client() as client, ThreadPoolExecutor(max_workers=1) as executor:
            approved = self.approve(client, self.select(client))
            replay = {"approval_id": approved["approval_id"]}
            future = executor.submit(client.post, API + "/trials", json=replay, auth=self.alice)
            try:
                self.assertTrue(self.worker.entered.wait(3))
                [running] = client.get(API + "/runs", auth=self.alice).json()["runs"]
                path = f"{API}/runs/{running['run_id']}/download"
                self.assertEqual(client.get(path, auth=self.alice).status_code, 409)
                self.assertEqual(client.post(API + "/proposals", json={"issue_number": 1681}, auth=self.bob).status_code, 409)
                with closing(sqlite3.connect(db)) as reader:
                    reader.execute("BEGIN")
                    self.assertEqual(reader.execute("SELECT status FROM runs").fetchone(), ("RUNNING",))
                    self.worker.continue_job.set()
                    response = future.result(timeout=4)
                    self.assertEqual(response.status_code, 503, response.text)
                    self.assertEqual(response.headers["X-PatchTrial-Run-ID"], running["run_id"])
                self.assertEqual(client.get(API, auth=self.bob).json()["worker"]["status"], "UNAVAILABLE")
                self.assertEqual(client.get(path, auth=self.alice).status_code, 409)
                self.assertEqual(client.post(API + "/proposals", json={"issue_number": 1681}, auth=self.bob).status_code, 503)
            finally:
                self.worker.continue_job.set()
        with self.client() as restarted:
            final = restarted.get(path, auth=self.bob).json()
            self.assertEqual((final["status"], final["reason"], final["result"]), ("INTERRUPTED", "SERVER_RESTARTED", None))
            self.assertEqual(restarted.post(API + "/trials", json=replay, auth=self.alice).status_code, 409)

    def test_receipt_format_does_not_depend_on_issue_markdown(self):
        title = "<em>literal</em> `metadata`"
        self.source.issue = {**ISSUE, "title": title, "body": "not part of receipt"}
        with self.client() as client:
            proposal = self.select(client)
            self.assertEqual(proposal["source"]["title"], title)
            self.assertNotIn("not part of receipt", json.dumps(proposal))

    def test_pr_summary_requires_membership_recomputes_and_leaves_saved_receipt_unchanged(self):
        hidden_title = "private-only sentinel title"
        self.source.issue = {**ISSUE, "title": hidden_title}
        self.worker.observation = sample_envelope()
        with self.client() as client:
            approved = self.approve(client, self.select(client))
            trial = client.post(API + "/trials", json={"approval_id": approved["approval_id"]}, auth=self.alice)
            self.assertEqual(trial.status_code, 200)
            run_id = trial.json()["run_id"]
            prefix = API + f"/runs/{run_id}"
            receipt = client.get(prefix + "/download", auth=self.alice)
            self.assertEqual(receipt.status_code, 200)
            route = prefix + "/pr-summary"
            self.assertEqual(client.get(route).status_code, 401)
            self.assertEqual(client.get(route, auth=self.outsider).status_code, 403)
            response = client.get(route, auth=self.alice)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(set(response.json()), {"markdown"})
            summary = response.json()["markdown"]
            self.assertIn("VERIFIED (7/7 checks passed)", summary)
            for private in (hidden_title, approved["approval_id"], run_id, IMAGE):
                self.assertNotIn(private, summary)
            self.assertEqual(client.get(prefix + "/download", auth=self.alice).content, receipt.content)
            altered = receipt.json()
            altered["result"]["checks"]["reference_matches"] = False
            with patch.object(TeamService, "read_run", return_value=json.dumps(altered).encode()):
                refused = client.get(route, auth=self.alice)
                self.assertEqual(refused.status_code, 409)
                self.assertNotIn(hidden_title, refused.text)
                self.assertNotIn("markdown", refused.json())
