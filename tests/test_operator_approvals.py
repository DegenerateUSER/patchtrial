from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from patchtrial.operators import Operators, create_operator_file
from patchtrial.web import create_app


class OperatorApprovals(unittest.TestCase):
    def test_credentials_require_a_private_file_and_are_never_saved_in_plain_text(self):
        with TemporaryDirectory() as folder:
            config = Path(folder) / "operators.json"
            credentials = create_operator_file(config, ("alice", "bob"))
            for token in credentials.values():
                self.assertNotIn(token, config.read_text())
            with self.assertRaises(FileExistsError):
                create_operator_file(config, ("charlie",))
            config.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode 0600"):
                Operators.load(config)

    def test_operator_review_and_audit_survive_restart_without_reusing_approval(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            operator_file = root / "operators.json"
            tokens = create_operator_file(operator_file, ("alice", "bob"))
            users = Operators.load(operator_file)
            alice, bob = ("alice", tokens["alice"]), ("bob", tokens["bob"])
            state = root / "state"

            def console():
                return TestClient(create_app(state_dir=state, operators=users), base_url="http://127.0.0.1:8765")

            with console() as client:
                self.assertEqual(client.get("/api/health").status_code, 200)
                self.assertEqual(client.get("/api/cases").status_code, 401)
                self.assertEqual(client.get("/api/cases", auth=("alice", tokens["bob"])).status_code, 401)
                proposal = client.post("/api/proposals", json={"case_id": "nova"}, auth=alice).json()
                other = client.post("/api/proposals", json={"case_id": "control"}, auth=bob).json()
                self.assertNotEqual(other["proposal_id"], proposal["proposal_id"])
                approve = {key: proposal[key] for key in ("proposal_id", "proposal_sha256")}
                self.assertEqual(client.post("/api/approvals", json=approve, auth=bob).status_code, 409)
                self.assertEqual(client.post("/api/reset", auth=bob).status_code, 200)
                self.assertEqual(client.post("/api/approvals", json=approve, auth=alice,
                                             headers={"Origin": "http://outside.invalid"}).status_code, 403)
                approved = client.post("/api/approvals", json=approve, auth=alice)
                self.assertEqual(approved.status_code, 200)
                trial_input = {"approval_id": approved.json()["approval_id"]}
                self.assertEqual(client.post("/api/trials", json=trial_input, auth=bob).status_code, 409)
                success = client.post("/api/trials", json=trial_input, auth=alice)
                self.assertEqual(success.status_code, 200, success.text)
                self.assertEqual(success.json()["status"], "VERIFIED")
                self.assertEqual(client.post("/api/trials", json=trial_input, auth=alice).status_code, 409)
                route = f"/api/runs/{success.json()['run_id']}/download"
                self.assertEqual(client.get(route).status_code, 401)
                record = client.get(route, auth=alice).json()
                self.assertEqual(record["approval"]["operator"], "alice")
                self.assertEqual(record["approval"]["proposal_sha256"], proposal["proposal_sha256"])

            with console() as restarted:
                audit = restarted.get("/api/approvals/recent", auth=bob).json()["approvals"]
                self.assertEqual(len(audit), 1)
                self.assertEqual(audit[0]["operator"], "alice")
                self.assertEqual(audit[0]["approval_id"], trial_input["approval_id"])
                self.assertEqual(restarted.get(route, auth=alice).json(), record)
                self.assertEqual(restarted.post("/api/trials", json=trial_input, auth=alice).status_code, 409)
            stored = (state / "runs.sqlite3").read_bytes()
            for token in tokens.values():
                self.assertNotIn(token.encode(), stored)
