"""Fixed, credential-isolated GitHub reads for the self-host console."""
import asyncio
from dataclasses import dataclass, field
import os
import re
import shutil
from urllib.parse import quote

import httpx

from .benchmark_verdict import loads_evidence_json
from .team_github import GitHubIssues, SourceRateLimited, SourceUnavailable
from .public_issue import (HOST, MAX_RESPONSE, MAX_URL, REPOSITORY, WEB,
                           IssueIdentity, PublicIssueError, issue_metadata)

OID = re.compile(r"[0-9a-f]{40}", re.ASCII)
BRANCH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._/-]{0,119}", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_.-]{8,512}", re.ASCII)
BAD_PROVIDER = "GitHub returned an incomplete or mismatched response."
NO_CREDENTIAL = "The configured GitHub credential source is unavailable."


def repository_key(url: str) -> str:
    match = REPOSITORY.fullmatch(url) if isinstance(url, str) and len(url) <= MAX_URL else None
    if not match or match[2] in {".", ".."} or match[2].lower().endswith(".git"):
        raise ValueError("Use https://github.com/owner/repo with no suffix, query, fragment or trailing slash.")
    return f"{match[1].lower()}/{match[2].lower()}"


def branch_name(value: str) -> str:
    if (not isinstance(value, str) or not BRANCH.fullmatch(value) or value.startswith(("-", "refs/"))
            or ".." in value or value.endswith(".")
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in value.split("/"))):
        raise ValueError("Use a literal branch name, not a tag, glob, full ref or Git expression.")
    return value


def oid(value) -> str:
    if not isinstance(value, str) or not OID.fullmatch(value):
        raise ValueError("Use a full lowercase Git object ID.")
    return value


async def installed_gh_token() -> str:
    """An opt-in service call. Never reads files or emits the token itself."""
    command = shutil.which("gh")
    if not command:
        raise PublicIssueError(503, NO_CREDENTIAL)
    env = {key: os.environ[key] for key in ("HOME", "PATH", "XDG_CONFIG_HOME", "GH_CONFIG_DIR") if key in os.environ}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
    process = None
    try:
        async with asyncio.timeout(4):
            process = await asyncio.create_subprocess_exec(
                os.path.abspath(command), "auth", "token", "--hostname", "github.com",
                cwd=os.path.abspath(os.sep), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=1024,
            )
            assert process.stdout is not None
            raw = await process.stdout.readexactly(1025)
            if len(raw) == 1025:
                raise ValueError("Credential response too large")
    except asyncio.IncompleteReadError as exc:
        raw = exc.partial
        # The pipe reached EOF; wait briefly for the CLI's actual exit before accepting anything.
        try:
            async with asyncio.timeout(1):
                assert process is not None
                code = await process.wait()
            result = raw.decode("ascii").removesuffix("\n").removesuffix("\r")
            if code == 0 and TOKEN.fullmatch(result):
                return result
        except (OSError, TimeoutError, UnicodeError):
            pass
        raise PublicIssueError(503, NO_CREDENTIAL) from None
    except (OSError, TimeoutError, ValueError):
        raise PublicIssueError(503, NO_CREDENTIAL) from None
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    raise PublicIssueError(503, NO_CREDENTIAL)


@dataclass(frozen=True)
class GitHubSource:
    mode: str = "anonymous"
    app_repos: tuple[str, ...] = ()
    app_token: str | None = field(default=None, repr=False)
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False, compare=False)
    app_installation: GitHubIssues | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.mode not in {"anonymous", "gh", "app"}:
            raise ValueError("Unknown GitHub source mode.")
        if self.mode == "app":
            token = self.app_token
            configured = ((token is not None and TOKEN.fullmatch(token) and token.startswith("ghs_")
                           and self.app_installation is None)
                          or (token is None and self.app_installation is not None and len(self.app_repos) == 1))
            if (not configured or not 0 < len(self.app_repos) <= 32
                    or any(repository_key(f"{WEB}/{repo}") != repo for repo in self.app_repos)):
                raise ValueError("App mode requires an installation credential and an explicit repository allowlist.")
        elif self.app_repos or self.app_token is not None or self.app_installation is not None:
            raise ValueError("App credentials and allowlists require App mode.")

    async def _get(self, repo: str, suffix: str = "") -> dict:
        if repository_key(f"{WEB}/{repo}") != repo:
            raise ValueError("Use the canonical GitHub repository identity.")
        headers = {"Accept": "application/vnd.github+json", "Accept-Encoding": "identity",
                   "User-Agent": "PatchTrial-self-host/1.0", "X-GitHub-Api-Version": "2022-11-28"}
        if self.mode == "app":
            if repo not in self.app_repos:
                raise PublicIssueError(403, "This repository is not allowed by the GitHub App configuration.")
            try:
                token = (await self.app_installation.contents_and_issues_token()
                         if self.app_installation is not None else self.app_token)
            except SourceRateLimited as exc:
                raise PublicIssueError(429, "GitHub limited these requests. Wait before trying again.") from exc
            except SourceUnavailable as exc:
                raise PublicIssueError(503, "The configured GitHub App could not verify Contents and Issues access.") from exc
            headers["Authorization"] = f"Bearer {token}"
        elif self.mode == "gh":
            headers["Authorization"] = f"Bearer {await installed_gh_token()}"
        try:
            async with asyncio.timeout(8), httpx.AsyncClient(transport=self.transport, trust_env=False,
                    follow_redirects=False, timeout=4, headers=headers) as client:
                async with client.stream("GET", f"{HOST}/repos/{repo}{suffix}") as response:
                    status = response.status_code
                    if status == 429 or (status == 403 and (response.headers.get("x-ratelimit-remaining") == "0"
                                                           or "retry-after" in response.headers)):
                        raise PublicIssueError(429, "GitHub limited these requests. Wait before trying again.")
                    if status == 404:
                        raise PublicIssueError(404, "GitHub did not find this resource, or it is not readable.")
                    if status in (401, 403):
                        raise PublicIssueError(503 if status == 401 else 403, "GitHub did not allow this read.")
                    if status != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise PublicIssueError(502, "GitHub did not return a successful bounded response. Redirects are not followed.")
                    raw = bytearray()
                    async for block in response.aiter_bytes(chunk_size=8192):
                        if len(raw) + len(block) > MAX_RESPONSE:
                            raise PublicIssueError(502, "GitHub's response exceeded the intake limit.")
                        raw.extend(block)
            data = loads_evidence_json(bytes(raw))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data
        except PublicIssueError:
            raise
        except (ValueError, RecursionError, TimeoutError, httpx.HTTPError):
            raise PublicIssueError(502, BAD_PROVIDER) from None

    async def repository(self, key: str) -> dict:
        data = await self._get(key)
        try:
            ident, private, default = data["id"], data["private"], data["default_branch"]
            self._identity(data["url"], f"{HOST}/repos/{key}")
            self._identity(data["html_url"], f"{WEB}/{key}")
            self._identity(data["full_name"], key)
            if (type(ident) is not int or not 0 < ident < 2**53 or type(private) is not bool
                    or not isinstance(default, str) or not 0 < len(default) <= 240 or not default.isprintable()):
                raise ValueError("Malformed repository metadata")
        except (KeyError, TypeError, ValueError):
            raise PublicIssueError(502, BAD_PROVIDER) from None
        return {"id": ident, "repository": key, "url": f"{WEB}/{key}", "default_branch": default, "private": private}

    async def issue(self, identity: IssueIdentity) -> dict:
        if type(identity.number) is not int or not 0 < identity.number <= 2_147_483_647:
            raise ValueError("Use an exact GitHub issue number.")
        return issue_metadata(identity, await self._get(identity.repository, f"/issues/{identity.number}"))

    async def revision(self, key: str, kind: str, value: str) -> dict:
        if kind == "branch":
            suffix = "/branches/" + quote(branch_name(value), safe="")
        elif kind == "commit":
            suffix = "/git/commits/" + oid(value)
        else:
            raise ValueError("Choose a GitHub branch or exact commit.")
        data = await self._get(key, suffix)
        url = f"{HOST}/repos/{key}"
        try:
            if kind == "branch":
                if data["name"] != value:
                    raise ValueError("Different branch")
                head = data["commit"]
                commit = oid(head["sha"])
                self._identity(head["url"], f"{url}/commits/{commit}")
                tree = head["commit"]["tree"]
            else:
                commit = oid(data["sha"])
                if commit != value:
                    raise ValueError("Different commit")
                self._identity(data["url"], f"{url}/git/commits/{commit}")
                tree = data["tree"]
            tree_sha = oid(tree["sha"])
            self._identity(tree["url"], f"{url}/git/trees/{tree_sha}")
        except (KeyError, TypeError, ValueError):
            raise PublicIssueError(502, BAD_PROVIDER) from None
        return {"commit": commit, "tree": tree_sha}

    @staticmethod
    def _identity(value, expected):
        if not isinstance(value, str) or value.lower() != expected:
            raise ValueError("Mismatched GitHub response identity")
