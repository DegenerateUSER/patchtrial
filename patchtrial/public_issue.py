"""One bounded anonymous GitHub issue GET. Remote prose is display data only."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
import re

import httpx

from .benchmark_verdict import loads_evidence_json

HOST = "https://api.github.com"
WEB = "https://github.com"
MAX_URL = 200
MAX_RESPONSE = 128 * 1024
MAX_DESCRIPTION = 4096
OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
REPO = r"[A-Za-z0-9_.-]{1,100}"
PREFIX = rf"{re.escape(WEB)}/({OWNER})/({REPO})"
REPOSITORY = re.compile(PREFIX, re.ASCII)
ISSUE = re.compile(PREFIX + r"/issues/([1-9][0-9]{0,9})", re.ASCII)


class PublicIssueError(ValueError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class IssueIdentity:
    owner: str
    repo: str
    number: int

    @property
    def repository(self):
        return f"{self.owner}/{self.repo}"

    @property
    def url(self):
        return f"{WEB}/{self.repository}/issues/{self.number}"

    @property
    def api_url(self):
        return f"{HOST}/repos/{self.repository}/issues/{self.number}"


def parse_urls(repository_url: str, issue_url: str) -> IssueIdentity:
    if (type(repository_url) is not str or type(issue_url) is not str
            or max(len(repository_url), len(issue_url)) > MAX_URL):
        raise ValueError("Provide the two exact HTTPS GitHub URLs.")
    repo, issue = REPOSITORY.fullmatch(repository_url), ISSUE.fullmatch(issue_url)
    if not repo or not issue or repo[2] in {".", ".."} or issue[2] in {".", ".."}:
        raise ValueError("Use https://github.com/owner/repo and https://github.com/owner/repo/issues/number without queries, fragments or trailing slashes.")
    if tuple(s.lower() for s in repo.groups()) != (issue[1].lower(), issue[2].lower()):
        raise ValueError("The repository and issue URLs must refer to the same GitHub owner and repository.")
    number = int(issue[3])
    if number > 2_147_483_647:
        raise ValueError("The GitHub issue number is out of range.")
    return IssueIdentity(repo[1].lower(), repo[2].lower(), number)


def issue_metadata(identity: IssueIdentity, item):
    if isinstance(item, dict) and "pull_request" in item:
        raise PublicIssueError(422, "That number identifies a pull request, not a GitHub issue.")
    try:
        ident, number, title, state, updated = (item[key] for key in ("id", "number", "title", "state", "updated_at"))
        expected_urls = {"url": identity.api_url, "html_url": identity.url,
                         "repository_url": f"{HOST}/repos/{identity.repository}"}
        if any(type(item[key]) is not str or item[key].lower() != expected for key, expected in expected_urls.items()):
            raise ValueError("Identity mismatch")
        if (type(ident) is not int or not 0 < ident <= (2**53 - 1) or type(number) is not int or number != identity.number
                or type(title) is not str or not 0 < len(title.strip()) <= 512 or len(title) > 512
                or state not in ("open", "closed") or not isinstance(updated, str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", updated)):
            raise ValueError("Malformed metadata")
        datetime.fromisoformat(updated)
        title.encode("utf-8")
        body = item.get("body")
        if body is not None and type(body) is not str:
            raise ValueError("Malformed description")
        description = (body or "")[:MAX_DESCRIPTION]
        description.encode("utf-8")
        return {"github_id": ident, "number": number, "repository": identity.repository, "url": identity.url,
                "title": title, "state": state, "updated_at": updated, "description": description}
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise PublicIssueError(502, "GitHub returned incomplete or mismatched issue metadata.") from exc


async def public_issue(identity: IssueIdentity, *, transport=None):
    headers = {"User-Agent": "PatchTrial-local-public-preview/1.0", "Accept": "application/vnd.github+json",
               "Accept-Encoding": "identity", "X-GitHub-Api-Version": "2022-11-28"}
    try:
        async with asyncio.timeout(10), httpx.AsyncClient(transport=transport, trust_env=False, headers=headers,
                                                        follow_redirects=False, timeout=4) as client:
            async with client.stream("GET", identity.api_url) as response:
                status = response.status_code
                if status in (403, 429) and (status == 429 or response.headers.get("x-ratelimit-remaining") == "0"
                                           or "retry-after" in response.headers):
                    raise PublicIssueError(429, "GitHub limited anonymous requests. Wait before trying again; no credentials will be requested.")
                if status == 404:
                    raise PublicIssueError(404, "GitHub did not return a public issue at those URLs.")
                if status != 200:
                    raise PublicIssueError(502, "GitHub did not return a successful public issue response. Redirects are not followed.")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise PublicIssueError(502, "GitHub returned an unexpected response encoding.")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    if len(raw) + len(chunk) > MAX_RESPONSE:
                        raise PublicIssueError(502, "The issue response exceeded the size limit.")
                    raw.extend(chunk)
        return issue_metadata(identity, loads_evidence_json(bytes(raw)))
    except PublicIssueError:
        raise
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, RecursionError) as exc:
        raise PublicIssueError(502, "The anonymous GitHub issue request could not be completed.") from exc
