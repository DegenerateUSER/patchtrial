"""HTTP contract for the local incident console; the engine is not stubbed."""
import importlib
import unittest

from fastapi.testclient import TestClient


def console():
    try:
        web = importlib.import_module("patchtrial.web")
    except ModuleNotFoundError as exc:
        raise AssertionError(f"The console API is not implemented: {exc}") from None
    return TestClient(web.create_app(), base_url="http://127.0.0.1:8765")


class ConsoleTests(unittest.TestCase):
    def test_cannot_run_without_current_locked_approval(self):
        with console() as client:
            self.assertEqual(client.post("/api/trials", json={"approval_id": "unapproved"}).status_code, 409)
            proposal = client.post("/api/proposals", json={"case_id": "nova"}).json()
            body = {"proposal_id": proposal["proposal_id"], "proposal_sha256": proposal["proposal_sha256"]}
            self.assertEqual(client.post("/api/approvals", json={**body, "proposal_sha256": "forged"}).status_code, 409)
            approval = client.post("/api/approvals", json=body).json()
            self.assertEqual(approval["status"], "APPROVED")
            self.assertEqual(client.post("/api/reset").json(), {"status": "RESET"})
            self.assertEqual(client.post("/api/trials", json={"approval_id": approval["approval_id"]}).status_code, 409)

    def test_denies_cross_origin_and_invalid_case(self):
        with console() as client:
            self.assertEqual(client.post("/api/proposals", headers={"Origin": "https://not-the-ui.invalid"},
                                         json={"case_id": "nova"}).status_code, 403)
            self.assertEqual(client.post("/api/proposals", json={"case_id": "unknown"}).status_code, 404)

    def test_browser_api_drives_a_three_way_trial(self):
        with console() as client:
            cases = client.get("/api/cases").json()
            self.assertIn("deterministic", cases["mode"])
            p = client.post("/api/proposals", json={"case_id": "archive"}).json()
            a = client.post("/api/approvals", json={"proposal_id": p["proposal_id"],
                                                   "proposal_sha256": p["proposal_sha256"]}).json()
            response = client.post("/api/trials", json={"approval_id": a["approval_id"]})
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertEqual(result["status"], "VERIFIED", result["notes"])
            self.assertEqual(result["case_id"], "archive")
            self.assertEqual([run["state"]["workspace_count"] for run in result["runs"]], [0, 0, 1])
