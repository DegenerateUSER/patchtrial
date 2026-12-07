"""Fail-closed Patch Lab API, without running the frozen candidate demo."""
from hashlib import sha256
import unittest

from fastapi.testclient import TestClient

from patchtrial.fixtures import propose
from patchtrial.web import create_app


ROOT = "/api/patch-lab"


class PatchLabTests(unittest.TestCase):
    def test_guided_console_has_no_lab_api_by_default(self):
        with TestClient(create_app(), base_url="http://127.0.0.1:18771") as client:
            self.assertEqual(client.get(ROOT).status_code, 404)

    def test_expectation_must_be_locked_before_candidates(self):
        with TestClient(create_app(patch_lab=True), base_url="http://127.0.0.1:18771") as client:
            meta = client.get(ROOT).json()
            self.assertEqual(meta["proposal_sha256"], propose("nova").digest)
            self.assertIsNone(meta["model"])
            self.assertEqual(client.post(ROOT + "/lock", json={"proposal_sha256": "0" * 64}).status_code, 409)
            self.assertEqual(client.post(ROOT + "/candidate", json={"run_id": "f" * 32, "revision": 0}).status_code, 409)
            self.assertEqual(client.post(ROOT + "/lock", headers={"Origin": "http://example.test"},
                json={"proposal_sha256": propose("nova").digest}).status_code, 403)

    def test_provider_contract_is_single_loopback_completion(self):
        import json

        from patchtrial.patch_lab_provider import InvalidCompletion, LocalPatchProvider, apply_edit, completion, request_text
        from patchtrial.sandbox import APP
        original = (APP / "activation.py").read_bytes()
        provider = LocalPatchProvider(18091, "test-local-model")
        baseline = {"http_statuses": [500, 500], "states_after_each_attempt": [{}, {}], "control_passed": True}
        expected = {"activation_id": "activation-nova"}
        body = json.loads(request_text(provider.model, original, expected, baseline))
        self.assertEqual(body["model"], provider.model)
        self.assertFalse(body["stream"])
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["required"], ["edit"])
        options = schema["properties"]["edit"]["enum"]
        self.assertEqual(set(options), {"keep", "remove_1", "remove_2", "remove_3"})
        prompt = body["messages"][1]["content"]
        self.assertIn("INSERT OR IGNORE", prompt)
        self.assertIn("[500, 500]", prompt)
        good = {"id": "chatcmpl-test", "model": provider.model, "choices": [{"finish_reason": "stop",
                "message": {"content": '{"edit":"remove_2"}'}}]}
        self.assertEqual(completion(json.dumps(good), provider.model, options), ("remove_2", "chatcmpl-test"))
        self.assertNotIn("INSERT OR IGNORE", apply_edit(original, "remove_2"))
        self.assertIn("if retry_flag", apply_edit(original, "remove_2"))
        with self.assertRaises(ValueError):
            apply_edit(original, "keep")
        good["choices"][0]["message"]["content"] = '{"edit":"remove_2","expected":{}}'
        with self.assertRaises(InvalidCompletion):
            completion(json.dumps(good), provider.model, options)

    def test_developer_handler_and_ineffective_control_share_locked_replay(self):
        from patchtrial.patch_lab import verify_evidence
        from test_patch_lab_handler import ACCEPTED, HEADER, INSERT, BASELINE

        with TestClient(create_app(patch_lab=True), base_url="http://127.0.0.1:18771") as client:
            locked = client.post(ROOT + "/lock", json={"proposal_sha256": propose("nova").digest})
            self.assertEqual(locked.status_code, 200, locked.text)
            lock = locked.json()
            target = {"run_id": lock["run_id"], "revision": lock["revision"]}
            self.assertEqual(lock["baseline"]["http_statuses"], [500, 500])

            def step(route, **payload):
                response = client.post(ROOT + route, json=target | payload)
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                target["revision"] = data["revision"]
                return data

            self.assertEqual(step("/candidate", handler=BASELINE)["status"], "HOLD")
            self.assertEqual(step("/candidate", handler="not a function")["status"], "HOLD")
            review = step("/candidate", handler=HEADER + INSERT + ACCEPTED)["review"]
            self.assertEqual(review["provenance"], {"source": "developer", "model_calls": 0})
            self.assertIn("-    if retry_flag:", review["diff"])
            self.assertNotIn("+    db.execute", review["diff"])
            step("/source", source="model")
            self.assertEqual(client.post(ROOT + "/replay", json=target | {
                "review_sha256": review["review_sha256"]}).status_code, 409)
            self.assertEqual(step("/candidate")["status"], "HOLD")
            step("/source", source="developer")
            for handler, status, rows in ((HEADER + INSERT + ACCEPTED, "VERIFIED", [1, 1]),
                    (HEADER + "    if not retry_flag:\n    " + INSERT + ACCEPTED, "REJECTED", [0, 0])):
                review = step("/candidate", handler=handler)["review"]
                tested = step("/replay", review_sha256=review["review_sha256"])
                receipt = tested["receipt"]
                self.assertEqual(verify_evidence(receipt), status)
                self.assertEqual(receipt["review"]["handler_sha256"], review["handler_sha256"])
                self.assertEqual(receipt["expectation_approval_sha256"], lock["expectation_approval_sha256"])
                self.assertEqual(receipt["candidate"]["http_statuses"], [200, 200])
                self.assertTrue(receipt["candidate"]["control_passed"])
                self.assertEqual([s["workspace_count"] for s in receipt["candidate"]["states_after_each_attempt"]], rows)
                download = client.get(ROOT + "/receipts/" + tested["receipt_id"])
                self.assertEqual(download.status_code, 200)
                self.assertEqual(sha256(download.content).hexdigest(), tested["receipt_sha256"])
                with self.assertRaises(ValueError):
                    verify_evidence(receipt | {"status": "VERIFIED" if status == "REJECTED" else "HOLD"})
                self.assertEqual(client.post(ROOT + "/replay", json=target | {
                    "review_sha256": review["review_sha256"]}).status_code, 409)
