"""Tests for fixed, read-only GitHub requests. All credentials and transport are fake."""
import unittest
from unittest.mock import AsyncMock, patch

import httpx

URL = "https://github.com/simonw/datasette"
REPO = "simonw/datasette"
API = "https://api.github.com/repos/" + REPO
COMMIT = "f40d838429f0c3ef963bb1561024b630f5f24804"
TREE = "49eb7aca66f6173541c840ee65bca0272dc5aca9"
ISSUE = {"id": 1177101697, "number": 1681, "state": "closed", "title": "Numeric filters",
         "url": API + "/issues/1681", "repository_url": API, "html_url": URL + "/issues/1681",
         "updated_at": "2022-03-22T12:00:00Z", "body": "Plain metadata; not runner instructions."}
REPOSITORY = {"id": 123, "full_name": REPO, "url": API, "html_url": URL,
              "private": False, "default_branch": "main", "clone_url": "https://unused.example.test/"}
BRANCH = {"name": "fix/filters", "commit": {"sha": COMMIT, "url": API + "/commits/" + COMMIT,
          "commit": {"tree": {"sha": TREE, "url": API + "/git/trees/" + TREE}}}}
OBJECT = {"sha": COMMIT, "url": API + "/git/commits/" + COMMIT,
          "tree": {"sha": TREE, "url": API + "/git/trees/" + TREE}}


class GitHubSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_repo_branch_commit_and_issue_are_bound_to_fixed_gets(self):
        from patchtrial.self_host_github import GitHubSource, repository_key
        from patchtrial.public_issue import parse_urls

        self.assertEqual(repository_key(URL.replace("simonw", "SimonW")), REPO)
        expected = iter([
            (b"/repos/simonw/datasette", REPOSITORY),
            (b"/repos/simonw/datasette/branches/fix%2Ffilters", BRANCH),
            (f"/repos/simonw/datasette/git/commits/{COMMIT}".encode(), OBJECT),
            (b"/repos/simonw/datasette/issues/1681", ISSUE),
        ])

        def get(request):
            path, reply = next(expected)
            self.assertEqual((request.method, request.url.host, request.url.raw_path), ("GET", "api.github.com", path))
            self.assertFalse({"authorization", "cookie", "proxy-authorization"} & set(request.headers))
            return httpx.Response(200, json=reply)

        source = GitHubSource(transport=httpx.MockTransport(get))
        self.assertEqual(await source.repository(REPO), {"id": 123, "repository": REPO, "url": URL,
                                                       "default_branch": "main", "private": False})
        identity = {"commit": COMMIT, "tree": TREE}
        self.assertEqual(await source.revision(REPO, "branch", "fix/filters"), identity)
        self.assertEqual(await source.revision(REPO, "commit", COMMIT), identity)
        self.assertEqual((await source.issue(parse_urls(URL, URL + "/issues/1681")))["github_id"], 1177101697)
        self.assertIsNone(next(expected, None))

    async def test_invalid_refs_and_repositories_stop_before_transport(self):
        from patchtrial.self_host_github import GitHubSource, repository_key

        def no_request(request):
            self.fail("Invalid input reached the GET transport")

        source = GitHubSource(transport=httpx.MockTransport(no_request))
        for invalid in (URL + "/", URL + "?query=1", URL.replace("https", "http"), URL.replace("github.com", "example.test"),
                        URL.replace("github.com", "github.com:443"), "https://github.com/owner/..", URL.replace("simonw", "%73imonw")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                repository_key(invalid)
        for value in ("--name", "a/../b", "feature/.hidden", "feature/ref.lock", "x//y", "refs/heads/main", "x@{0}", "a%2Fb", "x?y", "x\ny", "main."):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await source.revision(REPO, "branch", value)
        with self.assertRaises(ValueError):
            await source.revision(REPO, "commit", COMMIT[:7])
        with self.assertRaises(ValueError):
            await source.repository("simonw/datasette?x=1")

    async def test_provider_errors_do_not_follow_or_leak(self):
        from patchtrial.public_issue import PublicIssueError
        from patchtrial.self_host_github import GitHubSource

        for response, status in [
            (httpx.Response(301, headers={"location": "https://unused.example.test"}), 502),
            (httpx.Response(429, json={"message": "provider detail"}), 429),
            (httpx.Response(404, json={"message": "provider detail"}), 404),
            (httpx.Response(200, json=REPOSITORY | {"full_name": "elsewhere/datasette"}), 502),
            (httpx.Response(200, content=b"x" * 131_073), 502),
            (httpx.Response(200, json=REPOSITORY, headers={"content-encoding": "br"}), 502),
        ]:
            calls = []

            def get(request):
                calls.append(str(request.url))
                return response

            source = GitHubSource(transport=httpx.MockTransport(get))
            with self.subTest(status=status), self.assertRaises(PublicIssueError) as exc:
                await source.repository(REPO)
            self.assertEqual(exc.exception.status, status)
            self.assertNotIn("provider detail", str(exc.exception))
            self.assertEqual(calls, [API])

    async def test_wrong_branch_name_and_commit_or_tree_identity_fail_closed(self):
        from patchtrial.public_issue import PublicIssueError
        from patchtrial.self_host_github import GitHubSource

        for kind, value, result in (
            ("branch", "fix/filters", BRANCH | {"name": "fix/other"}),
            ("commit", COMMIT, OBJECT | {"sha": "0" * 40}),
            ("commit", COMMIT, OBJECT | {"tree": {"sha": TREE, "url": API.replace(REPO, "other/repo") + "/git/trees/" + TREE}}),
        ):
            source = GitHubSource(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
            with self.subTest(kind=kind), self.assertRaises(PublicIssueError) as exc:
                await source.revision(REPO, kind, value)
            self.assertEqual(exc.exception.status, 502)

    async def test_app_is_repo_scoped_and_gh_uses_only_an_injected_credential_source(self):
        from patchtrial.public_issue import PublicIssueError
        from patchtrial.self_host_github import GitHubSource

        seen = []
        mock_gh = AsyncMock(return_value="gho_test_only")

        def get(request):
            self.assertEqual(str(request.url), API)
            self.assertEqual(request.method, "GET")
            seen.append(request.headers.get("authorization"))
            return httpx.Response(200, json=REPOSITORY | {"private": True})

        transport = httpx.MockTransport(get)
        app = GitHubSource(mode="app", app_repos=(REPO,), app_token="ghs_fixture_only", transport=transport)
        with self.assertRaises(PublicIssueError) as exc:
            await app.repository("outside/scope")
        self.assertEqual(exc.exception.status, 403)
        self.assertEqual(seen, [])
        self.assertTrue((await app.repository(REPO))["private"])
        with patch("patchtrial.self_host_github.installed_gh_token", mock_gh):
            gh = GitHubSource(mode="gh", transport=transport)
            self.assertTrue((await gh.repository(REPO))["private"])
        self.assertEqual(seen, ["Bearer ghs_fixture_only", "Bearer gho_test_only"])
        mock_gh.assert_awaited_once()
        with self.assertRaises(ValueError):
            GitHubSource(mode="app", app_repos=(REPO,), app_token="arbitrary-token")
