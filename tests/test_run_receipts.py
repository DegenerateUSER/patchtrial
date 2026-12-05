"""Behavioral tests for restart-safe, downloadable synthetic replay evidence."""
import hashlib
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from patchtrial.web import create_app


ORIGIN = "http://127.0.0.1:8765"


def console(state_dir, **options):
    return TestClient(create_app(state_dir=state_dir, **options), base_url=ORIGIN)


def approve_case(client, case_id):
    proposal = client.post("/api/proposals", json={"case_id": case_id}).json()
    approval = client.post("/api/approvals", json={
        key: proposal[key] for key in ("proposal_id", "proposal_sha256")
    }).json()
    return proposal, approval


class RunReceiptTests(unittest.TestCase):
    def test_verified_receipt_persists_and_download_matches_after_restart(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            with console(state) as client:
                proposal, approval = approve_case(client, "nova")
                response = client.post("/api/trials", json={"approval_id": approval["approval_id"]})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["status"], "VERIFIED", result["notes"])
                self.assertRegex(result["run_id"], re.compile("[0-9a-f]{32}$"))
                path = f"/api/runs/{result['run_id']}"
                receipt = client.get(path + "/download")
                self.assertEqual(receipt.status_code, 200, receipt.text)
                self.assertEqual(receipt.headers["X-Receipt-SHA256"], hashlib.sha256(receipt.content).hexdigest())
                self.assertIn("attachment", receipt.headers["Content-Disposition"])
                body = receipt.json()
                self.assertEqual(body["schema"], "patchtrial-run/v1")
                self.assertEqual(body["scope"], "trusted-local-synthetic")
                self.assertEqual(body["run_id"], result["run_id"])
                self.assertEqual(body["status"], "VERIFIED")
                self.assertEqual(body["approval"]["proposal_sha256"], proposal["proposal_sha256"])
                self.assertEqual(body["approval"]["approval_sha256"], result["approval_sha256"])
                self.assertEqual(body["expected"], proposal["expected"])
                self.assertRegex(body["release"]["runner_sha256"], re.compile("[0-9a-f]{64}$"))
                self.assertEqual(body["result"], result)
                self.assertEqual([run["verdict"] for run in result["runs"]], ["REPRODUCED", "REJECTED", "PASSED"])
                self.assertEqual(client.post("/api/reset", json={}).status_code, 200)
            with console(state) as client:
                self.assertEqual(client.get(path + "/download").content, receipt.content)
                self.assertEqual(client.get(path).json(), body)
                self.assertEqual(client.get("/api/runs").json()["runs"][0]["run_id"], result["run_id"])
                self.assertEqual(client.post("/api/trials", json={"approval_id": approval["approval_id"]}).status_code, 409)
