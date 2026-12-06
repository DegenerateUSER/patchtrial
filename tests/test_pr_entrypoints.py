"""Normal PR commands and authenticated approval journal regression tests."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import cast
import unittest

from fastapi.testclient import TestClient

from patchtrial.offline_receipt import ReceiptCheckError, verify_receipt
from patchtrial.operators import Operators
from patchtrial.pr_datasette import review_description
from patchtrial.pr_review import PRReviewRunner
from patchtrial.pr_synapse import CatalogChanged, SURFACES, seal_catalog
from patchtrial.team_api import TeamService
from patchtrial.team_config import TeamConfig
from patchtrial.web import create_app

CASE = "datasette-1980"
ISSUE = {"number": 1980, "id": 1524867951, "title": "Datasette sort menu fixture", "state": "closed",
         "url": "https://github.com/simonw/datasette/issues/1980", "updated_at": "2026-09-24T18:51:53Z"}


class FixtureSource:
    async def get_issue(self, number):
        return ISSUE if number == ISSUE["number"] else None


class FixtureOperators:
    def authenticate(self, authorization):
        return "reviewer" if authorization == "public-local-test-marker" else None


class TestRunner(PRReviewRunner):
    def status(self, case):
        return {"status": "READY", "reason": "TEST_FIXTURE"}

    async def review(self, case, candidate):
        return {**review_description(candidate), "discovery": self.catalog("old catalog")}

    @staticmethod
    def catalog(description):
        surface = SURFACES[CASE]
        return seal_catalog({"tools": [{"name": "capture_sort_menu", "description": description,
                                       "inputSchema": {"type": "object"}}]}, case_id=CASE,
                            contract_sha256=surface.contract_sha256, generated_sha256=surface.generated_sha256)


class NormalEntrypointsTests(unittest.TestCase):
    def test_linux_review_cli_does_not_require_a_mac_cli_path(self):
        from argparse import ArgumentParser

        from patchtrial.pr_cli import add_parser

        parser = ArgumentParser()
        add_parser(parser.add_subparsers(dest="command"), __import__("argparse"))
        args = parser.parse_args(["review-pr", "review", "--review-vendor", "/stage/vendor",
                                  "--review-inputs", "/stage/inputs", "--case", CASE])
        self.assertEqual(args.review_vendor, Path("/stage/vendor"))
        self.assertIsNone(args.synapse_cli)

    def test_kanboard_has_no_legacy_worker_fallback_without_discovery(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            config = TeamConfig.model_validate({"version": 2, "team_id": "local-qa",
                "repository": "kanboard/kanboard", "repository_id": 16238673, "operator_names": ["reviewer"],
                "github_app": {"client_id": "fixture", "installation_id": 1, "private_key_file": "/unused-fixture"},
                "reviewed_issues": [{"number": 5376, "github_id": 1994769734, "case_id": "kanboard-5376",
                                     "worker_image_id": "sha256:" + "a" * 64}]})
            with (TestClient(create_app(state_dir=root / "journal", operators=cast(Operators, FixtureOperators()),
                      team=TeamService(config, source=FixtureSource())), base_url="http://127.0.0.1") as client):
                client.headers["Authorization"] = "public-local-test-marker"
                self.assertEqual(client.get("/api/team").json()["reviewed_cases"][0]["worker"],
                                 {"status": "UNAVAILABLE", "reason": "SYNAPSE_REVIEW_RUNTIME_NOT_CONFIGURED"})

    def test_cli_exposes_review_and_run_without_replacing_synthetic_candidate(self):
        result = subprocess.run([sys.executable, "-B", "-m", "patchtrial", "review-pr", "--help"],
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("review", result.stdout)
        self.assertIn("run", result.stdout)

    def test_authenticated_stale_catalog_yields_downloadable_hold_without_app(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            config = TeamConfig.model_validate({"version": 2, "team_id": "local-qa",
                "repository": "simonw/datasette", "repository_id": 107914493, "operator_names": ["reviewer"],
                "github_app": {"client_id": "fixture", "installation_id": 1, "private_key_file": "/unused-fixture"},
                "reviewed_issues": [{"number": 1980, "github_id": ISSUE["id"], "case_id": CASE}]})
            runner = TestRunner(cli=None, inputs=root, scratch=root)

            async def stale(*args):
                raise CatalogChanged(runner.catalog("refreshed catalog"))

            from unittest.mock import patch
            with (patch.object(runner.synapse, "invoke", side_effect=stale),
                  patch.object(runner.synapse, "review", return_value=runner.catalog("old catalog")),
                  TestClient(create_app(state_dir=root / "journal", operators=cast(Operators, FixtureOperators()),
                      team=TeamService(config, source=FixtureSource(), pr_runner=runner)),
                      base_url="http://127.0.0.1") as client):
                self.assertEqual(client.post("/api/team/proposals", json={"issue_number": 1980}).status_code, 401)
                client.headers["Authorization"] = "public-local-test-marker"
                proposed = client.post("/api/team/proposals", json={"issue_number": 1980, "candidate": "noop"})
                self.assertEqual(proposed.status_code, 200, proposed.text)
                proposal = proposed.json()
                self.assertEqual(proposal["review"]["candidate"], "noop")
                self.assertEqual(proposal["review"]["discovery"]["catalog"]["tools"][0]["name"], "capture_sort_menu")
                approval = client.post("/api/team/approvals", json={key: proposal[key] for key in
                    ("proposal_id", "proposal_sha256")})
                self.assertEqual(approval.status_code, 200, approval.text)
                payload = {"approval_id": approval.json()["approval_id"]}
                run = client.post("/api/team/trials", json=payload)
                self.assertEqual(run.status_code, 200, run.text)
                self.assertEqual(run.json()["reason"], "STALE_SYNAPSE_CATALOG")
                self.assertEqual(client.post("/api/team/trials", json=payload).status_code, 409)
                saved = client.get(f"/api/team/runs/{run.json()['run_id']}/download")
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["result"]["evidence"]["dispatch_count"], 0)
                self.assertEqual(verify_receipt(saved.content, saved.headers["X-Receipt-SHA256"]).verdict, "HOLD")
                with self.assertRaises(ReceiptCheckError):
                    tampered = saved.content.replace(b"STALE_SYNAPSE_CATALOG", b"VERIFIED")
                    verify_receipt(tampered, sha256(tampered).hexdigest())
