"""GitHub App intake contract against a local HTTP transport, not an installation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt

from patchtrial.team_github import GitHubIssues, SourceRateLimited, SourceUnavailable


REPO = "example-team/issues"
REPO_ID = 2345
INSTALLATION = 11
CLIENT_ID = "Iv23TestFixture"


def issue(number=6, **parts):
    return {"id": 700 + number, "number": number, "repository_url": f"https://api.github.com/repos/{REPO}",
            "title": "Metadata only", "state": "open", "updated_at": "2026-01-01T00:00:00Z", **parts}


class GitHubIssuesTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public = private.public_key()
        cls.private = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption())

    def setUp(self):
        self.key = Path(self.enterContext(TemporaryDirectory())) / "fixture.pem"
        self.key.write_bytes(self.private)
        self.key.chmod(0o600)
        self.requests = []
        self.scoped_repos = [{"id": REPO_ID, "full_name": REPO}]
        self.permissions = {"issues": "read", "metadata": "read"}
        self.inbox = httpx.Response(200, json=[])
        self.single = httpx.Response(200, json=issue())
        self.gh = GitHubIssues(REPO, REPO_ID, INSTALLATION, CLIENT_ID, self.key,
                               transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        self.assertEqual(request.url.host, "api.github.com")
        self.assertEqual(request.headers["X-GitHub-Api-Version"], "2026-03-10")
        path = request.url.path
        self.requests.append((request.method, path))
        if path == f"/app/installations/{INSTALLATION}/access_tokens":
            self.assertEqual(request.method, "POST")
            self.assertEqual(json.loads(request.content), {"repository_ids": [REPO_ID], "permissions": {"issues": "read"}})
            token = request.headers["Authorization"].removeprefix("Bearer ")
            claims = jwt.decode(token, self.public, algorithms=["RS256"], issuer=CLIENT_ID)
            self.assertLessEqual(claims["exp"] - claims["iat"], 600)
            return httpx.Response(201, json={"token": "test-fixture-installation-token", "expires_at": "2100-01-01T00:00:00Z",
                                             "permissions": self.permissions})
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["Authorization"], "Bearer test-fixture-installation-token")
        if path == "/installation/repositories":
            return httpx.Response(200, json={"total_count": len(self.scoped_repos), "repositories": self.scoped_repos})
        if path == f"/repos/{REPO}/issues":
            self.assertEqual(request.url.params["per_page"], "20")
            self.assertEqual(request.url.params["state"], "all")
            return self.inbox
        if path == f"/repos/{REPO}/issues/6":
            return self.single
        self.fail(f"Unexpected path: {path}")

    async def test_mints_narrow_installation_token_and_empty_page_is_success(self):
        self.assertEqual(await self.gh.list_issues(1), ([], False))
        self.assertEqual(await self.gh.list_issues(1), ([], False))
        self.assertEqual(self.requests, [("POST", f"/app/installations/{INSTALLATION}/access_tokens"),
                                        ("GET", "/installation/repositories"),
                                        ("GET", f"/repos/{REPO}/issues"), ("GET", f"/repos/{REPO}/issues")])

    async def test_projects_metadata_only_and_skips_prs_without_following_link(self):
        self.inbox = httpx.Response(200, headers={"Link": '<https://invalid.example/>; rel="next"'},
            json=[issue(pull_request={}), issue(7, title="<em>literal</em>", body="not trusted", html_url="https://invalid.example")])
        self.assertEqual(await self.gh.list_issues(1), ([{"id": 707, "number": 7, "state": "open",
            "title": "<em>literal</em>", "updated_at": "2026-01-01T00:00:00Z", "url": f"https://github.com/{REPO}/issues/7"}], True))
        self.assertEqual(self.requests[-1], ("GET", f"/repos/{REPO}/issues"))

    async def test_rate_limit_429_cooldown_suppresses_duplicate_requests(self):
        self.inbox = httpx.Response(429, headers={"Retry-After": "23"})
        for _ in range(2):
            with self.assertRaises(SourceRateLimited) as error:
                await self.gh.list_issues(1)
            self.assertEqual(error.exception.retry_after, 23)
        self.assertEqual(self.requests.count(("GET", f"/repos/{REPO}/issues")), 1)

    async def test_permission_or_scope_expansion_disables_reads(self):
        self.permissions["contents"] = "read"
        with self.assertRaises(SourceUnavailable):
            await self.gh.list_issues(1)
        self.permissions.pop("contents")
        self.scoped_repos.append({"id": 4567, "full_name": "example-team/other"})
        with self.assertRaises(SourceUnavailable):
            await self.gh.list_issues(1)
        self.assertNotIn(("GET", f"/repos/{REPO}/issues"), self.requests)

    async def test_unsafe_key_mode_does_not_send_a_request(self):
        self.key.chmod(0o644)
        with self.assertRaises(SourceUnavailable):
            await self.gh.list_issues(1)
        self.assertEqual(self.requests, [])

    async def test_issue_missing_or_pr_is_not_a_proposal_candidate(self):
        self.single = httpx.Response(404)
        self.assertIsNone(await self.gh.get_issue(6))
        self.single = httpx.Response(200, json=issue(pull_request={}))
        self.assertIsNone(await self.gh.get_issue(6))
        self.single = httpx.Response(200, json=issue(7))
        with self.assertRaises(SourceUnavailable):
            await self.gh.get_issue(6)
        self.single = httpx.Response(200, json=issue())
        self.assertEqual((await self.gh.get_issue(6))["id"], 706)

    async def test_rejects_unbounded_or_redirected_source_responses(self):
        self.inbox = httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
        with self.assertRaises(SourceUnavailable):
            await self.gh.list_issues(1)
        self.inbox = httpx.Response(302, headers={"Location": "https://invalid.example/"})
        with self.assertRaises(SourceUnavailable):
            await self.gh.list_issues(1)
        self.assertEqual(self.requests[-1], ("GET", f"/repos/{REPO}/issues"))
