"""The public issue preview is not execution authority."""
from hashlib import sha256
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from patchtrial.web import create_app


BASE = "/api/issue-connect"
REPO = "https://github.com/simonw/datasette"
ISSUE = REPO + "/issues/1681"
URLS = {"repository_url": REPO, "issue_url": ISSUE}
MOCK_ISSUE = {"id": 1177101697, "number": 1681, "state": "closed", "title": "Numeric filters",
              "url": "https://api.github.com/repos/simonw/datasette/issues/1681",
              "repository_url": "https://api.github.com/repos/simonw/datasette", "html_url": ISSUE,
              "updated_at": "2026-09-15T20:14:31Z", "body": "Fixture prose, not runner instructions."}


class PublicIssueTests(unittest.IsolatedAsyncioTestCase):
    async def test_https_identity_and_anonymous_request(self):
        from patchtrial.public_issue import public_issue, parse_urls

        def handle(request):
            self.assertEqual(str(request.url), MOCK_ISSUE["url"])
            self.assertEqual(request.method, "GET")
            self.assertFalse({"authorization", "cookie", "proxy-authorization"} & set(request.headers))
            return httpx.Response(200, json=MOCK_ISSUE)

        identity = parse_urls(REPO, ISSUE)
        result = await public_issue(identity, transport=httpx.MockTransport(handle))
        self.assertEqual((result["github_id"], result["repository"], result["state"]), (1177101697, "simonw/datasette", "closed"))
        for repo, issue in (
            (REPO, ISSUE.replace("simonw", "another")), (REPO, ISSUE + "?x=1"), (REPO, ISSUE + "/"),
            (REPO, ISSUE.replace("1681", "01681")), (REPO, ISSUE.replace("issues", "pull")),
            (REPO.replace("https://", "http://"), ISSUE), (REPO.replace("github.com", "github.com:443"), ISSUE),
            (REPO.replace("github.com", "github.com.example.test"), ISSUE),
            (REPO.replace("github.com", "user@github.com"), ISSUE), (REPO, "\n" + ISSUE),
            (REPO, ISSUE.replace("simonw", "%73imonw")),
        ):
            with self.subTest(repo=repo, issue=issue), self.assertRaises(ValueError):
                parse_urls(repo, issue)

    async def test_api_identity_errors_and_redirects_fail_closed(self):
        from patchtrial.public_issue import PublicIssueError, public_issue, parse_urls

        identity = parse_urls(REPO, ISSUE)
        for response, expected in (
            (httpx.Response(404), 404), (httpx.Response(429), 429), (httpx.Response(500), 502),
            (httpx.Response(301, headers={"location": "https://example.test/"}), 502),
            (httpx.Response(200, json=MOCK_ISSUE | {"number": 99}), 502),
            (httpx.Response(200, json=MOCK_ISSUE | {"repository_url": "https://api.github.com/repos/other/datasette"}), 502),
            (httpx.Response(200, json=MOCK_ISSUE | {"pull_request": {}}), 422),
            (httpx.Response(200, content=b"x" * 131073), 502),
        ):
            calls = []
            with self.subTest(expected=expected), self.assertRaises(PublicIssueError) as ctx:
                def handle(request):
                    calls.append(str(request.url))
                    return response
                await public_issue(identity, transport=httpx.MockTransport(handle))
            self.assertEqual(ctx.exception.status, expected)
            self.assertEqual(calls, [MOCK_ISSUE["url"]])


class ApprovalTests(unittest.TestCase):
    def test_disabled_unmatched_unavailable_and_wrong_digest_cannot_run(self):
        from patchtrial.public_issue import issue_metadata, parse_urls

        known = issue_metadata(parse_urls(REPO, ISSUE), MOCK_ISSUE)
        with TestClient(create_app(), base_url="http://127.0.0.1:18773") as client:
            self.assertEqual(client.get(BASE).status_code, 404)
        with (patch("patchtrial.issue_connect_api.public_issue", AsyncMock(return_value=known)) as fetch,
              TestClient(create_app(issue_connect=True), base_url="http://127.0.0.1:18773") as client):
            no = client.post(BASE + "/preview", json=URLS | {"issue_url": ISSUE.replace("simonw", "another")})
            self.assertEqual(no.status_code, 422)
            fetch.assert_not_called()
            self.assertEqual(client.post(BASE + "/preview", json=URLS, headers={"Origin": "https://example.test"}).status_code, 403)
            data = client.post(BASE + "/preview", json=URLS).json()
            self.assertEqual(data["status"], "PROPOSED")
            approval_args = {key: data[key] for key in ("proposal_id", "proposal_sha256")}
            self.assertEqual(client.post(BASE + "/approve", json=approval_args | {"proposal_sha256": "0" * 64}).status_code, 409)
            approval = client.post(BASE + "/approve", json=approval_args).json()
            self.assertFalse(approval["sources"]["developer"]["available"])
            self.assertFalse(approval["sources"]["model"]["available"])
            keys = {key: approval[key] for key in ("approval_id", "approval_sha256")}
            invocation = keys | {"source": "developer", "candidate_commit": data["plan"]["reference_commit"]}
            self.assertEqual(client.post(BASE + "/replay", json=invocation).status_code, 409)
            self.assertEqual(client.post(BASE + "/approve", json=approval_args).status_code, 409)
            fetch.return_value = known | {"github_id": 99}
            draft = client.post(BASE + "/preview", json=URLS).json()
            self.assertEqual((draft["status"], draft["plan"], draft["proposal_id"]), ("NEEDS_RECIPE", None, None))
            self.assertEqual(client.post(BASE + "/approve", json=approval_args).status_code, 409)
            self.assertEqual(client.post(BASE + "/replay", json=invocation).status_code, 409)

    def test_exact_approved_source_consumed_even_if_runtime_holds(self):
        from patchtrial.public_issue import issue_metadata, parse_urls

        known = issue_metadata(parse_urls(REPO, ISSUE), MOCK_ISSUE)
        runtime = AsyncMock(side_effect=RuntimeError("Diagnostic must not reach the browser"))
        with (patch("patchtrial.issue_connect_api.public_issue", AsyncMock(return_value=known)),
              TestClient(create_app(issue_connect=True, issue_runtime=runtime), base_url="http://127.0.0.1:18773") as client):
            data = client.post(BASE + "/preview", json=URLS).json()
            runtime.assert_not_awaited()
            args = {key: data[key] for key in ("proposal_id", "proposal_sha256")}
            approval = client.post(BASE + "/approve", json=args).json()
            self.assertTrue(approval["sources"]["developer"]["available"])
            runtime.assert_not_awaited()
            verify = {key: approval[key] for key in ("approval_id", "approval_sha256")}
            verify |= {"source": "developer", "candidate_commit": data["plan"]["reference_commit"]}
            self.assertEqual(client.post(BASE + "/replay", json=verify | {"source": "model"}).status_code, 409)
            self.assertEqual(client.post(BASE + "/replay", json=verify | {"candidate_commit": "0" * 40}).status_code, 409)
            self.assertEqual(client.post(BASE + "/replay", json=verify | {"approval_sha256": "0" * 64}).status_code, 409)
            runtime.assert_not_awaited()
            held = client.post(BASE + "/replay", json=verify).json()
            self.assertEqual(held["status"], "HOLD")
            self.assertIsNone(held["mcp_calls"])
            receipt = client.get(BASE + "/receipts/" + held["receipt_id"])
            self.assertEqual(sha256(receipt.content).hexdigest(), held["receipt_sha256"])
            self.assertEqual(receipt.json()["decision_sha256"], held["decision_sha256"])
            self.assertNotIn("Diagnostic", receipt.text)
            self.assertEqual(client.post(BASE + "/replay", json=verify).status_code, 409)
            runtime.assert_awaited_once()
