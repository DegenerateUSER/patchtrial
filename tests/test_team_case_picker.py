"""One journal and approval flow for two reviewed recipes; mock boundary I/O only."""
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from patchtrial.operators import Operators, create_operator_file
from patchtrial.team_api import TeamService
from patchtrial.team_config import TeamConfig
from patchtrial.team_worker import WorkerError
from patchtrial.web import create_app

from test_team_api import API, BASE_URL, Worker
from test_team_kanboard import capture as kanboard_envelope
from test_team_worker import sample_envelope as datasette_envelope


DATASETTE = "datasette-1681"
KANBOARD = "kanboard-5376"
REPO = "test-fixtures/tracker"
ENROLLMENTS = [
    {"number": 17, "github_id": 70017, "case_id": DATASETTE, "worker_image_id": "sha256:" + "a" * 64},
    {"number": 23, "github_id": 70023, "case_id": KANBOARD, "worker_image_id": "sha256:" + "b" * 64},
]


def config_payload(root, **overrides):
    return {"version": 2, "team_id": "test-reviewers", "repository": REPO, "repository_id": 321,
            "operator_names": ["alice", "bob"], "reviewed_issues": ENROLLMENTS,
            "github_app": {"client_id": "LocalTesting", "installation_id": 56,
                           "private_key_file": str(root / "unused.pem")}, **overrides}


class TrackingIssues:
    def __init__(self):
        self.rows = {
            item["number"]: {"number": item["number"], "id": item["github_id"], "title": item["case_id"],
                             "state": "closed", "updated_at": "2026-01-01T00:00:00Z",
                             "url": f"https://github.com/{REPO}/issues/{item['number']}"}
            for item in ENROLLMENTS
        }
        self.fetches = []

    async def list_issues(self, page):
        return [self.rows[17]], False

    async def get_issue(self, number):
        self.fetches.append(number)
        return self.rows.get(number)


class CasePickerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        auth = self.root / "operators.json"
        credentials = create_operator_file(auth, ("alice", "bob"))
        self.operators = Operators.load(auth)
        self.alice, self.bob = [(name, credentials[name]) for name in ("alice", "bob")]
        self.source = TrackingIssues()
        self.workers = {case: Worker() for case in (DATASETTE, KANBOARD)}
        self.workers[DATASETTE].observation = datasette_envelope()
        self.workers[KANBOARD].observation = kanboard_envelope()

    def client(self, config=None):
        config = config or TeamConfig.model_validate(config_payload(self.root))
        workers = {row.case_id: self.workers[row.case_id] for row in config.replays}
        service = TeamService(config, source=self.source, workers=workers)
        app = create_app(state_dir=self.root / "state", operators=self.operators, team=service)
        return TestClient(app, base_url=BASE_URL)

    def post(self, client, route, payload, *, status=200, actor=None):
        response = client.post(API + route, json=payload, auth=actor or self.alice)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def approve(self, client, proposal, **options):
        return self.post(client, "/approvals", {k: proposal[k] for k in ("proposal_id", "proposal_sha256")}, **options)

    def test_each_picker_selection_binds_the_worker_and_equivalent_saved_receipt(self):
        run_ids, receipts = [], {}
        with self.client() as client:
            denied = client.get(API)
            self.assertEqual(denied.status_code, 401)
            result = client.get(API, auth=self.alice).json()
            self.assertEqual([(row["issue_number"], row["case_id"], row["worker"]["status"])
                              for row in result["reviewed_cases"]], [(17, DATASETTE, "READY"), (23, KANBOARD, "READY")])
            self.assertEqual([row["number"] for row in client.get(API + "/issues", auth=self.alice).json()["issues"]], [17])
            for enrolled in ENROLLMENTS:
                case, number = enrolled["case_id"], enrolled["number"]
                with self.subTest(case=case):
                    proposal = self.post(client, "/proposals", {"issue_number": number})
                    self.assertEqual(proposal["source"]["github_id"], enrolled["github_id"])
                    self.assertEqual(proposal["review"]["case_id"], case)
                    self.assertEqual(proposal["review"]["worker"]["image_id"], enrolled["worker_image_id"])
                    approval = self.approve(client, proposal)
                    trial = self.post(client, "/trials", {"approval_id": approval["approval_id"]})
                    self.assertEqual(trial["status"], "VERIFIED")
                    self.assertEqual(len(trial["checks"]), 7)
                    self.assertTrue(all(trial["checks"].values()))
                    run_id = trial["run_id"]
                    run_ids.append(run_id)
                    download = f"{API}/runs/{run_id}/download"
                    saved = client.get(download, auth=self.alice)
                    self.assertEqual(saved.status_code, 200)
                    self.assertEqual(saved.headers["X-Receipt-SHA256"], sha256(saved.content).hexdigest())
                    receipts[download] = saved.content
                    data = saved.json()
                    self.assertEqual(data["case"], {"id": case})
                    self.assertEqual(data["review"], proposal["review"])
                    self.assertEqual(data["approval"]["proposal_sha256"], proposal["proposal_sha256"])
                    self.assertEqual(data["result"]["evidence"]["case_id"], case)
        self.assertEqual(self.source.fetches, [17, 23])
        self.assertEqual(self.workers[DATASETTE].calls, run_ids[:1])
        self.assertEqual(self.workers[KANBOARD].calls, run_ids[1:])
        with self.client() as restarted:
            runs = restarted.get(API + "/runs", auth=self.alice).json()["runs"]
            self.assertEqual([row["run_id"] for row in runs], run_ids[::-1])
            audit = restarted.get(API + "/approvals/recent", auth=self.alice).json()["approvals"]
            self.assertEqual([row["consumed_run_id"] for row in audit], run_ids[::-1])
            for route, before in receipts.items():
                self.assertEqual(restarted.get(route, auth=self.alice).content, before)

    def test_invalid_enrollments_fail_closed(self):
        first, second = ENROLLMENTS
        malformed = [
            {"version": True}, {"version": "2"}, {"version": 1}, {"reviewed_issue": None}, {"worker_image_id": None},
            {"reviewed_issues": []}, {"reviewed_issues": [first, second, first]},
            {"reviewed_issues": [{**first, "case_id": "unreviewed"}, second]},
            {"reviewed_issues": [{**first, "worker_image_id": "latest"}, second]},
            {"reviewed_issues": [{**first, "ref": "main"}, second]},
            {"repository": "simonw/datasette", "repository_id": 107914493},
        ] + [{"reviewed_issues": [first, {**second, key: first[key]}]} for key in ("number", "github_id", "case_id")]
        for changes in malformed:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                TeamConfig.model_validate(config_payload(self.root, **changes))

    def test_unenrolled_issue_overrides_and_cross_identity_never_reach_a_worker(self):
        with self.client() as client:
            self.post(client, "/proposals", {"issue_number": 18}, status=409)
            self.post(client, "/proposals", {"issue_number": 17, "case_id": KANBOARD}, status=422)
            self.post(client, "/proposals", {"issue_number": 17, "worker_image_id": ENROLLMENTS[1]["worker_image_id"]}, status=422)
            self.assertEqual(self.source.fetches, [])
            self.source.rows[17] = self.source.rows[23]  # Wrong, but itself enrolled, pair returned by the source.
            self.post(client, "/proposals", {"issue_number": 17}, status=409)
            self.assertEqual(self.source.fetches, [17])
            self.assertEqual(client.get(API + "/runs", auth=self.alice).json()["runs"], [])
        self.assertFalse(any(worker.calls for worker in self.workers.values()))

    def test_worker_unavailable_for_one_case_cannot_borrow_the_other_cases_readiness(self):
        self.workers[KANBOARD].ready = False
        with self.client() as client:
            result = client.get(API, auth=self.alice).json()
            self.assertEqual({row["case_id"]: row["worker"]["status"] for row in result["reviewed_cases"]},
                             {DATASETTE: "READY", KANBOARD: "UNAVAILABLE"})
            blocked = self.post(client, "/proposals", {"issue_number": 23})
            self.approve(client, blocked, status=503)
            self.assertEqual(client.get(API + "/approvals/recent", auth=self.alice).json()["approvals"], [])

    def test_switching_cases_invalidates_older_approval(self):
        with self.client() as client:
            old = self.post(client, "/proposals", {"issue_number": 17})
            approval = self.approve(client, old)
            new = self.post(client, "/proposals", {"issue_number": 23})
            self.post(client, "/trials", {"approval_id": approval["approval_id"]}, status=409)
            self.approve(client, old, status=409)
            self.approve(client, new, actor=self.bob, status=409)
            self.approve(client, new)
        self.assertFalse(any(worker.calls for worker in self.workers.values()))

    def test_one_active_slot_blocks_other_approved_case(self):
        worker = self.workers[DATASETTE]
        worker.continue_job.clear()
        with self.client() as client, ThreadPoolExecutor(max_workers=1) as executor:
            old = self.approve(client, self.post(client, "/proposals", {"issue_number": 17}))
            other = self.approve(client, self.post(client, "/proposals", {"issue_number": 23}, actor=self.bob), actor=self.bob)
            running = executor.submit(client.post, API + "/trials", json={"approval_id": old["approval_id"]}, auth=self.alice)
            try:
                self.assertTrue(worker.entered.wait(3))
                status = client.get(API, auth=self.alice).json()["reviewed_cases"]
                self.assertEqual([row["worker"]["reason"] for row in status], ["TRIAL_RUNNING", "TRIAL_RUNNING"])
                self.post(client, "/trials", {"approval_id": other["approval_id"]}, status=409, actor=self.bob)
                self.assertFalse(self.workers[KANBOARD].calls)
            finally:
                worker.continue_job.set()
            self.assertEqual(running.result(timeout=4).json()["status"], "VERIFIED")
            final = self.post(client, "/trials", {"approval_id": other["approval_id"]}, actor=self.bob)
            self.assertEqual(final["status"], "VERIFIED")

    def test_uncertain_cleanup_blocks_both_cases_without_losing_the_receipt(self):
        self.workers[DATASETTE].error = WorkerError("CONTAINER_CLEANUP_FAILED")
        with self.client() as client:
            old = self.approve(client, self.post(client, "/proposals", {"issue_number": 17}))
            other = self.approve(client, self.post(client, "/proposals", {"issue_number": 23}, actor=self.bob), actor=self.bob)
            halted = client.post(API + "/trials", json={"approval_id": old["approval_id"]}, auth=self.alice)
            self.assertEqual(halted.status_code, 503)
            ident = halted.headers["X-PatchTrial-Run-ID"]
            saved = client.get(API + f"/runs/{ident}/download", auth=self.alice)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((saved.json()["status"], saved.json()["reason"]), ("INTERRUPTED", "CONTAINER_CLEANUP_FAILED"))
            self.post(client, "/trials", {"approval_id": other["approval_id"]}, status=503, actor=self.bob)
            self.assertFalse(self.workers[KANBOARD].calls)
            result = client.get(API, auth=self.alice).json()
            self.assertEqual([row["worker"]["reason"] for row in result["reviewed_cases"]], ["CONTAINER_CLEANUP_FAILED"] * 2)
            next_proposal = self.post(client, "/proposals", {"issue_number": 23})
            self.approve(client, next_proposal, status=503)

    def test_trial_start_during_either_case_probe_blocks_the_entire_readiness_snapshot(self):
        busy = {"status": "UNAVAILABLE", "reason": "TRIAL_RUNNING"}
        for number, running_case, probing_case in ((23, KANBOARD, DATASETTE), (17, DATASETTE, KANBOARD)):
            with self.subTest(probing_case=probing_case), self.client() as client, ThreadPoolExecutor(max_workers=2) as executor:
                runner, probing = self.workers[running_case], self.workers[probing_case]
                approved = self.approve(client, self.post(client, "/proposals", {"issue_number": number}))
                runner.continue_job.clear()
                entered, release = Event(), Event()
                original_status = probing.status

                def paused_probe():
                    entered.set()
                    if not release.wait(4):
                        raise TimeoutError("Readiness probe was not released")
                    return original_status()

                with patch.object(probing, "status", side_effect=paused_probe):
                    info = executor.submit(client.get, API, auth=self.bob)
                    try:
                        self.assertTrue(entered.wait(3))
                        running = executor.submit(client.post, API + "/trials", auth=self.alice,
                                                  json={"approval_id": approved["approval_id"]})
                        self.assertTrue(runner.entered.wait(3))
                        release.set()
                        response = info.result(timeout=4)
                        self.assertEqual(response.status_code, 200, response.text)
                        snapshot = response.json()
                        self.assertEqual(snapshot["worker"], busy, snapshot)
                        self.assertEqual([row["worker"] for row in snapshot["reviewed_cases"]], [busy, busy])
                    finally:
                        release.set()
                        runner.continue_job.set()
                    self.assertEqual(running.result(timeout=4).json()["status"], "VERIFIED")
                self.assertEqual(client.get(API, auth=self.bob).json()["worker"]["status"], "READY")

    def test_v1_journal_reopens_unchanged_under_v2(self):
        first = ENROLLMENTS[0]
        legacy = config_payload(self.root, version=1, worker_image_id=first["worker_image_id"],
                                reviewed_issue={key: first[key] for key in ("number", "github_id", "case_id")})
        del legacy["reviewed_issues"]
        with self.client(TeamConfig.model_validate(legacy)) as client:
            self.assertNotIn("reviewed_cases", client.get(API, auth=self.alice).json())
            approval = self.approve(client, self.post(client, "/proposals", {"issue_number": 17}))
            trial = self.post(client, "/trials", {"approval_id": approval["approval_id"]})
            url = f"{API}/runs/{trial['run_id']}/download"
            before = client.get(url, auth=self.alice)
            self.assertEqual(before.status_code, 200)
        with self.client() as client:
            after = client.get(url, auth=self.alice)
            self.assertEqual(after.status_code, 200)
            self.assertEqual(after.content, before.content)
            self.assertEqual(after.headers["X-Receipt-SHA256"], before.headers["X-Receipt-SHA256"])
