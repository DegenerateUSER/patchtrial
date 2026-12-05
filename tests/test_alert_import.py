"""Only a screened, single Grafana-format demo alert can start an imported replay."""
import asyncio
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from patchtrial.web import create_app


def example(case="archive", fingerprint="c6eadffa33fcdf37"):
    return {
        "status": "firing", "truncatedAlerts": 0,
        "alerts": [{
            "status": "firing", "fingerprint": fingerprint,
            "labels": {"alertname": "WorkspaceActivationFailed", "environment": "patchtrial-demo",
                       "activation_id": f"activation-{case}", "customer_id": f"customer-{case}"},
            "annotations": {"description": "NOT_PART_OF_REVIEW"},
            "generatorURL": "https://not-a-demo-source.invalid/incident",
        }],
        "message": "NOT_PART_OF_REVIEW",
    }


def identity(proposal):
    return {key: proposal[key] for key in ("proposal_id", "proposal_sha256")}


class ImportedAlertTests(unittest.TestCase):
    def console(self):
        return TestClient(create_app(), base_url="http://127.0.0.1:8765")

    def test_imported_alert_carries_only_screened_evidence_into_approved_real_replay(self):
        with self.console() as client:
            guided = client.post("/api/proposals", json={"case_id": "archive"}).json()
            response = client.post("/api/alert-proposals", json=example())
            self.assertEqual(response.status_code, 200, response.text)
            proposal = response.json()
            self.assertIn("Grafana-format", proposal["alert"]["source"])
            self.assertIn("Fingerprint: c6eadffa33fcdf37", proposal["alert"]["lines"])
            self.assertNotIn("NOT_PART_OF_REVIEW", response.text)
            self.assertNotIn("not-a-demo-source", response.text)
            self.assertEqual(proposal["case"]["id"], "archive")
            self.assertEqual(proposal["expected"]["activation_id"], "activation-archive")
            self.assertNotEqual(proposal["proposal_sha256"], guided["proposal_sha256"])
            old = {**identity(proposal), "proposal_sha256": guided["proposal_sha256"]}
            self.assertEqual(client.post("/api/approvals", json=old).status_code, 409)
            locked = client.post("/api/approvals", json=identity(proposal))
            self.assertEqual(locked.status_code, 200, locked.text)
            trial = client.post("/api/trials", json={"approval_id": locked.json()["approval_id"]})
            self.assertEqual(trial.status_code, 200, trial.text)
            result = trial.json()
            self.assertEqual(result["status"], "VERIFIED", result["notes"])
            self.assertEqual(result["case_id"], "archive")
            self.assertEqual([row["verdict"] for row in result["runs"]], ["REPRODUCED", "REJECTED", "PASSED"])
            self.assertEqual([row["state"]["workspace_count"] for row in result["runs"]], [0, 0, 1])
            self.assertEqual(result["runs"][0]["tool_calls"][0]["arguments"], {"activation_id": "activation-archive"})

    def test_a_different_alert_fingerprint_requires_a_new_review(self):
        with self.console() as client:
            first = client.post("/api/alert-proposals", json=example())
            self.assertEqual(first.status_code, 200, first.text)
            second = client.post("/api/alert-proposals", json=example(fingerprint="0000000000000001"))
            self.assertEqual(second.status_code, 200, second.text)
            self.assertNotEqual(first.json()["proposal_sha256"], second.json()["proposal_sha256"])
            self.assertEqual(client.post("/api/approvals", json=identity(first.json())).status_code, 409)

    def test_ineligible_or_ambiguous_alerts_leave_no_old_approval(self):
        notifications = {"group resolved": {**example(), "status": "resolved"},
                         "two alerts": {**example(), "alerts": example()["alerts"] * 2},
                         "truncated": {**example(), "truncatedAlerts": 1},
                         "invalid count": {**example(), "truncatedAlerts": False},
                         "unknown case": example("outside-demo"), "healthy fixture": example("control"),
                         "item resolved": example(), "mixed identities": example(),
                         "wrong rule": example(), "wrong environment": example(), "wrong fingerprint": example()}
        notifications["item resolved"]["alerts"][0]["status"] = "resolved"
        notifications["mixed identities"]["alerts"][0]["labels"]["customer_id"] = "customer-nova"
        notifications["wrong rule"]["alerts"][0]["labels"]["alertname"] = "AnotherRule"
        notifications["wrong environment"]["alerts"][0]["labels"]["environment"] = "production"
        notifications["wrong fingerprint"]["alerts"][0]["fingerprint"] = "unrecognized"
        with self.console() as client:
            for name, notification in notifications.items():
                with self.subTest(name=name):
                    selected = client.post("/api/proposals", json={"case_id": "nova"}).json()
                    previous = client.post("/api/approvals", json=identity(selected)).json()
                    response = client.post("/api/alert-proposals", json=notification)
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertNotIn("proposal_id", response.json())
                    self.assertEqual(client.post("/api/approvals", json=identity(selected)).status_code, 409)
                    self.assertEqual(client.post("/api/trials", json={"approval_id": previous["approval_id"]}).status_code, 409)

    def test_ignored_fields_do_not_change_the_reviewed_alert(self):
        with self.console() as client:
            original = example()
            first = client.post("/api/alert-proposals", json=original)
            self.assertEqual(first.status_code, 200, first.text)
            changed = example()
            changed["message"] = "A different message"
            changed["alerts"][0]["annotations"] = {"summary": "Different text"}
            changed["alerts"][0]["generatorURL"] = "https://different-demo-source.invalid/ignored"
            second = client.post("/api/alert-proposals", json=changed)
            self.assertEqual(second.status_code, 200, second.text)
            for field in ("alert", "proposal_sha256", "expected"):
                self.assertEqual(first.json()[field], second.json()[field])

    def test_malformed_paste_replaces_review_but_cross_origin_request_does_not(self):
        with self.console() as client:
            endpoint = "/api/alert-proposals"
            initial = client.post(endpoint, json=example())
            self.assertEqual(initial.status_code, 200, initial.text)
            listed = identity(initial.json())
            self.assertEqual(client.post(endpoint, json=example(), headers={"Origin": "https://outside.invalid"}).status_code, 403)
            locked = client.post("/api/approvals", json=listed)
            self.assertEqual(locked.status_code, 200, locked.text)
            malformed = client.post(endpoint, content=b"{", headers={"Content-Type": "application/json"})
            self.assertEqual(malformed.status_code, 400, malformed.text)
            self.assertEqual(client.post("/api/approvals", json=listed).status_code, 409)
            self.assertEqual(client.post("/api/trials", json={"approval_id": locked.json()["approval_id"]}).status_code, 409)

    def test_bounded_json_transport_and_same_origin_rules_are_enforced(self):
        with self.console() as client:
            endpoint = "/api/alert-proposals"
            headers = {"Content-Type": "application/json"}
            self.assertEqual(client.post(endpoint, content=b"{" + b" " * 16_384, headers=headers).status_code, 413)
            for body in (b"{", b'{"status":"resolved","status":"firing"}', b'"\xff"', b"NaN"):
                with self.subTest(body=body):
                    self.assertEqual(client.post(endpoint, content=body, headers=headers).status_code, 400)
            self.assertEqual(client.post(endpoint, content="{}", headers={"Content-Type": "text/plain"}).status_code, 415)
            cross_origin = client.post(endpoint, json=example(), headers={"Origin": "https://outside.invalid"})
            self.assertEqual(cross_origin.status_code, 403)

    def test_catalog_provides_a_valid_synthetic_example(self):
        with self.console() as client:
            catalog = client.get("/api/cases").json()
            self.assertIn("alert_example", catalog)
            response = client.post("/api/alert-proposals", json=catalog["alert_example"])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["case"]["id"], "nova")


class AlertUploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://127.0.0.1:8765"))
        proposal = await self.client.post("/api/alert-proposals", json=example())
        self.assertEqual(proposal.status_code, 200, proposal.text)
        self.proposal = identity(proposal.json())
        approval = await self.client.post("/api/approvals", json=self.proposal)
        self.assertEqual(approval.status_code, 200, approval.text)
        self.approval_id = approval.json()["approval_id"]

    async def assert_can_review_fresh_alert_only(self):
        previous = await self.client.post("/api/approvals", json=self.proposal)
        self.assertEqual(previous.status_code, 409, previous.text)
        stale = await self.client.post("/api/trials", json={"approval_id": self.approval_id})
        self.assertEqual(stale.status_code, 409, stale.text)
        fresh = await self.client.post("/api/alert-proposals", json=example("nova"))
        self.assertEqual(fresh.status_code, 200, fresh.text)

    async def test_incomplete_upload_has_a_deadline_and_releases_the_console_slot(self):
        async def unfinished_body():
            yield b"{"
            await asyncio.Event().wait()

        with patch("patchtrial.web.ALERT_READ_TIMEOUT_SECONDS", 0.05, create=True):
            try:
                response = await asyncio.wait_for(self.client.post(
                    "/api/alert-proposals", content=unfinished_body(), headers={"Content-Type": "application/json"}
                ), timeout=1)
            except TimeoutError:
                self.fail("The alert handler did not time out the unfinished body")
        self.assertEqual(response.status_code, 408, response.text)
        await self.assert_can_review_fresh_alert_only()

    async def test_disconnected_upload_exits_cleanly_and_does_not_restore_stale_approval(self):
        events = iter([{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}])
        sent = []

        async def receive():
            return next(events, {"type": "http.disconnect"})

        async def send(event):
            sent.append(event)

        # Exercise the ASGI handler in-process, with no open network connection.
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/api/alert-proposals",
                 "query_string": b"", "headers": [(b"host", b"127.0.0.1:8765"), (b"content-type", b"application/json")],
                 "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8765)}
        await asyncio.wait_for(self.app(scope, receive, send), timeout=1)
        self.assertEqual([event["status"] for event in sent if event["type"] == "http.response.start"], [400])
        await self.assert_can_review_fresh_alert_only()
