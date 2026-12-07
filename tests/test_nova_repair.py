import json
from hashlib import sha256
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from patchtrial import nova_repair
from patchtrial.web import create_app

ROOT = "/api/patch-lab/repair"


def proposal(*files):
    return json.dumps({"reason": "Restore the currency and cents in the rendered receipt.",
                       "files": [{"path": path, "content": content} for path, content in files]})


class NovaRepairTests(unittest.TestCase):
    def setUp(self):
        baseline = nova_repair.baseline_files()
        template = ("templates/total.txt", "Total: ${currency} ${amount}\n")
        money = ("money.py", baseline["money.py"].replace("//", "/"))
        self.partial = proposal(template)
        self.complete = proposal(template, money)

    def test_retry_receives_failed_check_and_verifies_both_files_through_synapse(self):
        with (
            patch("patchtrial.self_host_model._request_codex", new_callable=AsyncMock,
                  side_effect=[self.partial, self.complete]) as model,
            patch("patchtrial.self_host_model.available", return_value={"codex": True, "openai": False}),
            TestClient(create_app(patch_lab=True), base_url="http://127.0.0.1:18774") as client,
        ):
            setup = client.get(ROOT).json()
            params = {"proposal_sha256": setup["proposal_sha256"], "max_retries": 2, "consent": True}
            no_consent = client.post(ROOT, json=params | {"consent": False})
            stale = client.post(ROOT, json=params | {"proposal_sha256": "a" * 64})
            self.assertEqual((no_consent.status_code, stale.status_code), (422, 409))
            model.assert_not_awaited()
            response = client.post(ROOT, json=params)
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            receipt = data["receipt"]
            first, final = receipt["attempts"]
            self.assertEqual([first["status"], final["status"], receipt["status"]],
                             ["REJECTED", "VERIFIED", "VERIFIED"])
            self.assertEqual(model.await_count, 2)
            first_prompt, retry_prompt = (json.loads(call.args[0]) for call in model.call_args_list)
            self.assertEqual(first_prompt["locked_checks"], retry_prompt["locked_checks"])
            self.assertEqual(first_prompt["fixture_files"], nova_repair.baseline_files())
            self.assertEqual(retry_prompt["previous_attempts"], [first])
            self.assertEqual(first["replay"]["checks"][0]["actual"], "Total: USD 12.00")
            self.assertEqual(first["replay"]["checks"][0]["expected"], "Total: USD 12.34")
            self.assertEqual({file["path"] for file in final["review"]["files"]}, set(nova_repair.EDITABLE))
            self.assertEqual(sum(check["control"] for check in final["replay"]["checks"]), 2)
            self.assertTrue(all(check["passed"] for check in final["replay"]["checks"]))
            self.assertEqual({step["tool"] for step in final["replay"]["synapse"]}, {"run_benchmark_step"})
            download = client.get(f"{ROOT}/receipts/{receipt['receipt_id']}")
            self.assertEqual(download.json(), receipt)
            self.assertEqual(sha256(download.content).hexdigest(), data["receipt_sha256"])

    def test_review_limits_the_files_and_code_that_can_run(self):
        original = nova_repair.baseline_files()
        for invalid in (
            proposal(("render.py", original["render.py"] + "\n")),
            proposal(("money.py", original["money.py"] + "\nextra = 1\n")),
            proposal(("templates/total.txt", "Total: ${unknown}\n")),
        ):
            with self.subTest(candidate=invalid), self.assertRaises(ValueError):
                nova_repair.review_patch(original, invalid)

    def test_exhaustion_and_duplicate_patch_stop_without_a_verified_receipt(self):
        with (
            patch("patchtrial.self_host_model.available", return_value={"codex": True, "openai": False}),
            TestClient(create_app(patch_lab=True), base_url="http://127.0.0.1:18774") as client,
        ):
            setup = client.get(ROOT).json()
            params = {"proposal_sha256": setup["proposal_sha256"], "consent": True}
            for retries, statuses in ((0, ["REJECTED"]), (3, ["REJECTED", "HOLD"])):
                with self.subTest(retries=retries), patch("patchtrial.self_host_model._request_codex",
                        new_callable=AsyncMock, return_value=self.partial) as model:
                    response = client.post(ROOT, json=params | {"max_retries": retries})
                    self.assertEqual(response.status_code, 200, response.text)
                    receipt = response.json()["receipt"]
                    self.assertEqual(receipt["status"], "HOLD")
                    self.assertEqual([attempt["status"] for attempt in receipt["attempts"]], statuses)
                    self.assertEqual(model.await_count, len(statuses))
