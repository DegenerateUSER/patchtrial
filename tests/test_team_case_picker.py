"""One journal for the shared discovery lane and the distinct older Datasette lane."""
import asyncio
from contextlib import contextmanager, ExitStack
from dataclasses import asdict
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from patchtrial.offline_receipt import verify_receipt
from patchtrial.operators import Operators, create_operator_file
from patchtrial.pr_review import PRReviewRunner, RUN_SCHEMA
from patchtrial.pr_synapse import DiscoveryUnavailable, SURFACES, TOOLS, require_catalog, seal_catalog
from patchtrial.team_api import TeamService
from patchtrial.team_config import TeamConfig
from patchtrial.team_store import TeamStore
from patchtrial.team_worker import WorkerError
from patchtrial.web import create_app

from test_offline_receipt import rebind, sample_receipt
from test_pr_kanboard import _evidence as kanboard_captures
from test_team_api import API, BASE_URL, Worker
from test_team_worker import sample_envelope as datasette_envelope


DATASETTE = "datasette-1681"
KANBOARD = "kanboard-5376"
SORT = "datasette-1980"
SNAPSHOT_KIND = "github-issue-snapshot"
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
        self.listed = [17]
        self.pages = []

    async def list_issues(self, page):
        self.pages.append(page)
        return [self.rows[number] for number in self.listed], False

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
        self.workers = {case: Worker() for case in (DATASETTE, KANBOARD, SORT)}
        self.workers[DATASETTE].observation = datasette_envelope()

    def load_config(self, **overrides):
        path = self.root / "team.json"
        path.write_text(json.dumps(config_payload(self.root, **overrides)), encoding="utf-8")
        path.chmod(0o600)
        return TeamConfig.load(path)

    @contextmanager
    def client(self, config=None, *, discovery=True):
        config = config or TeamConfig.model_validate(config_payload(self.root))
        enrolled = {row.case_id for row in config.replays}
        if config.canonical_datasette:
            enrolled.add(SORT)
        workers = {case: self.workers[case] for case in enrolled if case == DATASETTE}
        runner = PRReviewRunner(cli=None, inputs=self.root, scratch=self.root) if discovery and enrolled & {KANBOARD, SORT} else None
        service = TeamService(config, source=self.source, workers=workers, pr_runner=runner)
        with ExitStack() as stack:
            if runner is not None:
                # Exercise actual proposal, approval, comparison, and journal code.
                # Only substitute the external Synapse and PHP/SQLite boundaries.
                def catalog(case):
                    self.assertIn(case, enrolled & {KANBOARD, SORT})
                    surface = SURFACES[case]
                    return seal_catalog({"tools": [{"name": TOOLS[case], "inputSchema": {"type": "object"}}]},
                                        case_id=case, contract_sha256=surface.contract_sha256,
                                        generated_sha256=surface.generated_sha256)

                async def invoke(case, approved, observe):
                    if case == SORT:
                        raise DiscoveryUnavailable("No Datasette subprocess in the issue enrollment tests")
                    live = catalog(case)
                    require_catalog(approved, live)
                    app_response = await asyncio.to_thread(observe)
                    return {"tool": TOOLS[case], "arguments": dict(SURFACES[case].arguments), "bridge_http": 200,
                            "app": asdict(app_response), "catalog_sha256": live["catalog_sha256"], "duration_ms": 0}

                def capture_pair(_inputs, _runtime, candidate, *, stop):
                    self.workers[KANBOARD].observe(candidate, stop)
                    return kanboard_captures(candidate)

                stack.enter_context(patch.object(runner, "status", side_effect=lambda case: self.workers[case].status()))
                stack.enter_context(patch.object(runner.synapse, "review", side_effect=catalog))
                stack.enter_context(patch.object(runner.synapse, "invoke", side_effect=invoke))
                stack.enter_context(patch("patchtrial.pr_kanboard.capture_pair", side_effect=capture_pair))
            app = create_app(state_dir=self.root / "state", operators=self.operators, team=service)
            yield stack.enter_context(TestClient(app, base_url=BASE_URL))

    def post(self, client, route, payload, *, status=200, actor=None):
        response = client.post(API + route, json=payload, auth=actor or self.alice)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def approve(self, client, proposal, **options):
        return self.post(client, "/approvals", {k: proposal[k] for k in ("proposal_id", "proposal_sha256")}, **options)

    def test_authenticated_opt_in_proposes_the_official_issue_without_using_the_tracker(self):
        config = self.load_config(canonical_datasette=True)
        pick = {"issue_number": 1980, "source": SNAPSHOT_KIND, "candidate": "noop"}
        with self.client(config) as client:
            self.assertEqual(client.post(API + "/proposals", json=pick).status_code, 401)
            workspace = client.get(API, auth=self.alice).json()
            self.assertEqual(workspace["repository"], REPO)
            self.assertEqual(workspace["source"], "github-issues")
            [official] = [row for row in workspace["reviewed_cases"] if row["case_id"] == SORT]
            self.assertEqual(official, {"issue_number": 1980, "case_id": SORT, "source": SNAPSHOT_KIND,
                                       "repository": "simonw/datasette", "repository_id": 107914493,
                                       "url": "https://github.com/simonw/datasette/issues/1980",
                                       "worker": {"status": "READY", "reason": None}})
            proposal = self.post(client, "/proposals", pick)
            self.assertEqual(proposal["review"]["case_id"], SORT)
            self.assertEqual(proposal["review"]["candidate"], "noop")
            self.assertEqual(proposal["source"], {"kind": SNAPSHOT_KIND, "team_id": config.team_id,
                "repository": "simonw/datasette", "repository_id": 107914493, "number": 1980,
                "github_id": 1524867951, "url": "https://github.com/simonw/datasette/issues/1980",
                "title": '"Cannot sort table by id" when sortable_columns is used', "state": "closed",
                "updated_at": "2026-09-24T18:51:53Z",
                "snapshot_sha256": "8923afee3e6ac078e82e23f58ce58cc9d2b53c42b469cd4ec573b7110e36131d"})
            approval = self.approve(client, proposal)
            [audit] = client.get(API + "/approvals/recent", auth=self.alice).json()["approvals"]
            self.assertEqual(audit["approval_id"], approval["approval_id"])
            self.assertEqual(audit["source"], proposal["source"])
            trial = self.post(client, "/trials", {"approval_id": approval["approval_id"]})
            self.assertEqual((trial["status"], trial["reason"]), ("HOLD", "SYNAPSE_DISCOVERY_UNAVAILABLE"))
            saved = client.get(f"{API}/runs/{trial['run_id']}/download", auth=self.alice)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["source"], proposal["source"])
            self.assertEqual(saved.json()["result"]["evidence"]["dispatch_count"], 0)
            self.assertEqual(saved.headers["X-Receipt-SHA256"], sha256(saved.content).hexdigest())
        self.assertEqual(self.source.fetches, [])
        self.assertEqual(self.source.pages, [])
        self.assertFalse(any(worker.calls for worker in self.workers.values()))

    def test_same_number_in_the_tracker_is_metadata_only_without_a_tracking_enrollment(self):
        self.source.rows[1980] = {**self.source.rows[17], "number": 1980, "id": 771980,
                                  "url": f"https://github.com/{REPO}/issues/1980"}
        self.source.listed = [1980]
        with self.client(self.load_config(canonical_datasette=True)) as client:
            [local] = client.get(API + "/issues", auth=self.alice).json()["issues"]
            self.assertEqual((local["number"], local["eligibility"]), (1980, "METADATA_ONLY"))
            self.assertNotIn("case_id", local)
            self.post(client, "/proposals", {"issue_number": 1980}, status=409)
            self.post(client, "/proposals", {"issue_number": 17, "source": SNAPSHOT_KIND}, status=409)
            self.post(client, "/proposals", {"issue_number": 1980, "source": SNAPSHOT_KIND,
                                             "github_id": 771980}, status=422)
            canonical = self.post(client, "/proposals", {"issue_number": 1980, "source": SNAPSHOT_KIND})
            self.assertEqual(canonical["source"]["github_id"], 1524867951)
        self.assertEqual(self.source.fetches, [])

    def test_enrolled_tracking_issue_can_share_the_number_but_not_the_snapshot_identity(self):
        first = {**ENROLLMENTS[0], "number": 1980, "github_id": 771980}
        config = self.load_config(canonical_datasette=True, reviewed_issues=[first, ENROLLMENTS[1]])
        tracker_url = f"https://github.com/{REPO}/issues/1980"
        self.source.rows[1980] = {**self.source.rows[17], "number": 1980, "id": 771980, "url": tracker_url}
        self.source.listed = [1980]
        with self.client(config) as client:
            workspace = client.get(API, auth=self.alice).json()
            self.assertEqual([(row["case_id"], row.get("source")) for row in workspace["reviewed_cases"]
                              if row["issue_number"] == 1980], [(DATASETTE, None), (SORT, SNAPSHOT_KIND)])
            [row] = client.get(API + "/issues", auth=self.alice).json()["issues"]
            self.assertEqual((row["case_id"], row["eligibility"]), (DATASETTE, "CURATED"))
            tracking = self.post(client, "/proposals", {"issue_number": 1980})
            self.assertEqual(tracking["review"]["case_id"], DATASETTE)
            self.assertEqual({key: tracking["source"][key] for key in ("kind", "repository", "repository_id", "github_id", "url")},
                             {"kind": "github-issue", "repository": REPO, "repository_id": config.repository_id,
                              "github_id": 771980, "url": tracker_url})
            self.source.rows[1980]["id"] = 1524867951  # A wrong ID must not cause a fallback to the snapshot.
            [row] = client.get(API + "/issues", auth=self.alice).json()["issues"]
            self.assertEqual(row["eligibility"], "METADATA_ONLY")
            self.post(client, "/proposals", {"issue_number": 1980}, status=409)
            canonical = self.post(client, "/proposals", {"issue_number": 1980, "source": SNAPSHOT_KIND})
            self.assertEqual(canonical["review"]["case_id"], SORT)
            self.assertEqual(canonical["source"]["url"], "https://github.com/simonw/datasette/issues/1980")
        self.assertEqual(self.source.fetches, [1980, 1980])

    def test_snapshot_is_unavailable_without_config_file_opt_in(self):
        for flags in ({}, {"canonical_datasette": False}):
            with (self.subTest(flags=flags),
                  patch("patchtrial.pr_issue_enrollment.SNAPSHOT_PATH", self.root / "missing.json"),
                  self.client(self.load_config(**flags)) as client):
                workspace = client.get(API, auth=self.alice).json()
                self.assertEqual([row["case_id"] for row in workspace["reviewed_cases"]], [DATASETTE, KANBOARD])
                self.post(client, "/proposals", {"issue_number": 1980, "source": SNAPSHOT_KIND}, status=409)
        self.assertEqual(self.source.fetches, [])

    def test_tracker_cannot_enroll_the_official_recipe_or_override_the_snapshot(self):
        sort = {"number": 1980, "github_id": 1524867951, "case_id": SORT}
        official = {"repository": "simonw/datasette", "repository_id": 107914493}
        invalid = [
            {"reviewed_issues": [sort]},
            {"reviewed_issues": [{**sort, "number": 19, "github_id": 7019}], "canonical_datasette": True},
            {**official, "reviewed_issues": [sort], "canonical_datasette": True},
            {**official, "reviewed_issues": [{**sort, "github_id": 771980}]},
            {**official, "reviewed_issues": [{**sort, "worker_image_id": ENROLLMENTS[0]["worker_image_id"]}]},
        ] + [{"canonical_datasette": value} for value in ("true", 1, None, sort)]
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.load_config(**changes)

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
                    self.assertEqual(proposal["review"]["worker"]["image_id"],
                                     None if case == KANBOARD else enrolled["worker_image_id"])
                    approval = self.approve(client, proposal)
                    trial = self.post(client, "/trials", {"approval_id": approval["approval_id"]})
                    self.assertEqual(trial["status"], "VERIFIED")
                    if case == KANBOARD:
                        self.assertTrue(trial["checks"]["approved_catalog_matches"])
                        self.assertTrue(trial["checks"]["generated_tool_called"])
                    else:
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
                    self.assertEqual(verify_receipt(saved.content, saved.headers["X-Receipt-SHA256"]).case_id, case)
                    if case == KANBOARD:
                        self.assertEqual(data["schema"], RUN_SCHEMA)
                        self.assertEqual(data["result"]["evidence"]["dispatch_count"], 2)
                    else:
                        self.assertEqual(data["schema"], "patchtrial-team-run/v1")
                        self.assertEqual(data["result"]["evidence"]["case_id"], case)
        self.assertEqual(self.source.fetches, [17, 23])
        self.assertEqual(self.workers[DATASETTE].calls, run_ids[:1])
        self.assertEqual(self.workers[KANBOARD].calls, ["fix"])
        with self.client(self.load_config(canonical_datasette=True)) as restarted:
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
            blocked = self.post(client, "/proposals", {"issue_number": 23}, status=503)
            self.assertEqual(blocked["detail"], "HOST_UNSUPPORTED")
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
            next_proposal = self.post(client, "/proposals", {"issue_number": 23}, status=503)
            self.assertEqual(next_proposal["detail"], "CONTAINER_CLEANUP_FAILED")

    def test_kanboard_trial_during_async_legacy_probe_blocks_entire_readiness_snapshot(self):
        busy = {"status": "UNAVAILABLE", "reason": "TRIAL_RUNNING"}
        with self.client() as client, ThreadPoolExecutor(max_workers=2) as executor:
            runner, probing = self.workers[KANBOARD], self.workers[DATASETTE]
            approved = self.approve(client, self.post(client, "/proposals", {"issue_number": 23}))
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

    def test_legacy_datasette_v1_journal_reopens_unchanged_under_v2(self):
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
        with self.client(TeamConfig.model_validate({**legacy, "canonical_datasette": True})) as opted_in:
            workspace = opted_in.get(API, auth=self.alice).json()
            self.assertEqual([row["case_id"] for row in workspace["reviewed_cases"]], [DATASETTE, SORT])
            self.assertEqual(opted_in.get(url, auth=self.alice).content, before.content)
        with self.client() as client:
            after = client.get(url, auth=self.alice)
            self.assertEqual(after.status_code, 200)
            self.assertEqual(after.content, before.content)
            self.assertEqual(after.headers["X-Receipt-SHA256"], before.headers["X-Receipt-SHA256"])

    def test_saved_kanboard_v1_receipt_is_readable_without_enabling_legacy_execution(self):
        payload = config_payload(self.root)
        old = sample_receipt(KANBOARD)
        old["source"].update(team_id=payload["team_id"], repository=REPO, repository_id=payload["repository_id"],
                             number=23, github_id=ENROLLMENTS[1]["github_id"], url=f"https://github.com/{REPO}/issues/23")
        rebind(old)
        ident = old["run_id"]
        state = self.root / "state"
        state.mkdir(mode=0o700)
        with TeamStore(state / "team", payload["team_id"], REPO, payload["repository_id"]).open() as store:
            store.approve_team(old["approval"], old["source"], old["review"])
            store.start_team({**old, "status": "RUNNING", "finished_at": None, "result": None})
            store.finish(old, result=old["result"])
            stored = store.get(ident)
            assert stored is not None, "Legacy receipt fixture was not saved"
            original = stored.encode()

        with self.client(discovery=False) as client:
            route = f"{API}/runs/{ident}"
            runs = client.get(API + "/runs", auth=self.alice).json()["runs"]
            self.assertEqual([row["run_id"] for row in runs], [ident])
            self.assertEqual(client.get(route, auth=self.alice).content, original)
            saved = client.get(route + "/download", auth=self.alice)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.content, original)
            self.assertEqual(verify_receipt(saved.content, saved.headers["X-Receipt-SHA256"]).verdict, "VERIFIED")
            summary = client.get(route + "/pr-summary", auth=self.alice)
            self.assertEqual(summary.status_code, 200, summary.text)
            self.assertIn("| Saved estimate | 0 h | 5 h |", summary.json()["markdown"])
            denied = self.post(client, "/proposals", {"issue_number": 23}, status=503)
            self.assertEqual(denied["detail"], "SYNAPSE_REVIEW_RUNTIME_NOT_CONFIGURED")
        self.assertFalse(any(worker.calls for worker in self.workers.values()))
