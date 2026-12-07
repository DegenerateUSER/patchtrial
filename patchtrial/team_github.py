"""Bounded GitHub App installation access to one opted-in issue repository."""
import asyncio
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import time

import httpx
import jwt

from .operators import parse_json_map
from .team_config import REPOSITORY


HOST = "https://api.github.com"
API_VERSION = "2026-03-10"
PAGE_SIZE = 20
MAX_PAGES = 10
MAX_RESPONSE = 1024 * 1024
MINUTE = 60


class SourceUnavailable(RuntimeError):
    """The source cannot be trusted or reached; never return provider diagnostics."""


class SourceRateLimited(SourceUnavailable):
    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__("GitHub Issues temporarily rate limited")


def _valid_id(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def _epoch(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("Bad timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Expected UTC offset")
    return parsed.timestamp()


def _json_constant(_):
    raise ValueError("Unexpected JSON constant")


def _sign(client_id, path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or not 1 <= info.st_size <= 16_384):
            raise ValueError("Use a private regular App key file")
        pem = stream.read(16_385)
    if len(pem) > 16_384:
        raise ValueError("App key exceeds its limit")
    now = int(time.time())
    return jwt.encode({"iat": now - 60, "exp": now + 9 * 60, "iss": client_id}, pem, algorithm="RS256")


class GitHubIssues:
    def __init__(self, repository: str, repository_id: int, installation_id: int, client_id: str,
                 private_key_file: Path, *, transport: httpx.AsyncBaseTransport | None = None,
                 read_contents: bool = False):
        if (not REPOSITORY.fullmatch(repository) or repository.partition("/")[2] in {".", ".."}
                or not _valid_id(repository_id) or not _valid_id(installation_id)
                or re.fullmatch(r"[A-Za-z0-9]{1,64}", client_id) is None or not private_key_file.is_absolute()):
            raise ValueError("Invalid GitHub App repository scope")
        self._repo = repository
        self._repo_url = f"{HOST}/repos/{repository}"
        self._repo_id = repository_id
        self._installation_id = installation_id
        self._client_id = client_id
        self._key = private_key_file
        self._transport = transport
        self._permissions = {"issues": "read", **({"contents": "read"} if read_contents else {})}
        self._lock = asyncio.Lock()
        self._token: tuple[str, float] | None = None
        self._rate_limit_until = 0.0

    async def list_issues(self, page: int):
        if type(page) is not int or not 1 <= page <= MAX_PAGES:
            raise ValueError("Invalid issue page")
        rows, more = await self._issues("", params={"state": "all", "sort": "updated", "direction": "desc",
                                                   "per_page": str(PAGE_SIZE), "page": str(page)})
        if type(rows) is not list or len(rows) > PAGE_SIZE:
            raise SourceUnavailable("Malformed GitHub issue page")
        out = [row for item in rows if (row := self._issue(item)) is not None]
        if len({row["id"] for row in out}) != len(out) or len({row["number"] for row in out}) != len(out):
            raise SourceUnavailable("Duplicate GitHub issues")
        return out, more and page < MAX_PAGES

    async def get_issue(self, number: int):
        if not _valid_id(number):
            raise ValueError("Invalid issue number")
        row, _ = await self._issues(f"/{number}", missing_ok=True)
        issue = self._issue(row) if row is not None else None
        if issue is not None and issue["number"] != number:
            raise SourceUnavailable("GitHub returned a different issue")
        return issue

    def _issue(self, item):
        if type(item) is not dict:
            raise SourceUnavailable("Malformed GitHub issue")
        if "pull_request" in item:
            return None
        try:
            number, item_id, state, title, updated = (item[key] for key in ("number", "id", "state", "title", "updated_at"))
            repo_url = item.get("repository_url")
            if (not _valid_id(number) or not _valid_id(item_id) or state not in ("open", "closed")
                    or not isinstance(repo_url, str) or repo_url.lower() != self._repo_url.lower()
                    or not isinstance(title, str) or len(title) > 512):
                raise ValueError("Malformed issue fields")
            title.encode("utf-8")  # Reject invalid Unicode surrogates before the UI or journal sees them.
            _epoch(updated)
        except (KeyError, ValueError, OverflowError):
            raise SourceUnavailable("Malformed GitHub issue metadata") from None
        return {"id": item_id, "number": number, "title": title, "state": state, "updated_at": updated,
                "url": f"https://github.com/{self._repo}/issues/{number}"}

    async def _issues(self, suffix, *, params=None, missing_ok=False):
        delay = self._rate_limit_until - time.monotonic()
        if delay > 0:
            raise SourceRateLimited(math.ceil(delay))
        if self._lock.locked():
            raise SourceUnavailable("GitHub Issues source is busy")
        try:
            async with self._lock, asyncio.timeout(12), httpx.AsyncClient(base_url=HOST, transport=self._transport,
                    trust_env=False, follow_redirects=False, timeout=4,
                    headers={"Accept": "application/vnd.github+json", "Accept-Encoding": "identity",
                             "X-GitHub-Api-Version": API_VERSION, "User-Agent": "PatchTrial-team"}) as client:
                token = await self._installation_token(client)
                return await self._read(client, "GET", f"/repos/{self._repo}/issues{suffix}", token, params=params,
                                        missing_ok=missing_ok)
        except (TimeoutError, OSError, httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, RecursionError):
            raise SourceUnavailable("GitHub Issues source is unavailable") from None

    async def contents_and_issues_token(self):
        if self._permissions.get("contents") != "read":
            raise SourceUnavailable("No scoped Contents permission is configured")
        try:
            async with self._lock, asyncio.timeout(8), httpx.AsyncClient(base_url=HOST, transport=self._transport,
                    trust_env=False, follow_redirects=False, timeout=4,
                    headers={"Accept": "application/vnd.github+json", "Accept-Encoding": "identity",
                             "X-GitHub-Api-Version": API_VERSION, "User-Agent": "PatchTrial-self-host"}) as client:
                return await self._installation_token(client)
        except (TimeoutError, OSError, httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, RecursionError):
            raise SourceUnavailable("GitHub App installation could not be authenticated") from None

    async def _installation_token(self, client):
        if self._token is not None and time.monotonic() < self._token[1]:
            return self._token[0]
        self._token = None
        claim = await asyncio.to_thread(_sign, self._client_id, self._key)
        data, _ = await self._read(client, "POST", f"/app/installations/{self._installation_id}/access_tokens",
                                   claim, payload={"repository_ids": [self._repo_id], "permissions": self._permissions})
        if type(data) is not dict:
            raise SourceUnavailable("GitHub installation response unavailable")
        token, perms = data.get("token"), data.get("permissions")
        if (type(perms) is not dict or any(perms.get(name) != value for name, value in self._permissions.items())
                or set(perms) - (set(self._permissions) | {"metadata"})
                or perms.get("metadata", "read") != "read" or type(token) is not str
                or re.fullmatch(r"[A-Za-z0-9_.-]{1,2048}", token) is None):
            raise SourceUnavailable("GitHub installation token scope mismatch")
        lifetime = min(_epoch(data.get("expires_at")) - time.time(), 3600)
        if lifetime <= 30:
            raise SourceUnavailable("GitHub installation credential expired")
        # Validate the granted installation scope rather than treating a public-repo GET as proof.
        scope, _ = await self._read(client, "GET", "/installation/repositories", token, params={"per_page": "2"})
        if type(scope) is not dict or type(scope.get("total_count")) is not int or scope["total_count"] != 1:
            raise SourceUnavailable("GitHub installation repository scope mismatch")
        repos = scope.get("repositories")
        if not isinstance(repos, list) or len(repos) != 1 or type(repos[0]) is not dict:
            raise SourceUnavailable("GitHub installation repository scope mismatch")
        target = repos[0]
        if (not _valid_id(target.get("id")) or target["id"] != self._repo_id
                or not isinstance(target.get("full_name"), str) or target["full_name"].lower() != self._repo.lower()):
            raise SourceUnavailable("GitHub installation repository scope mismatch")
        self._token = token, time.monotonic() + lifetime - 30
        return token

    async def _read(self, client, method, path, bearer, *, params=None, payload=None, missing_ok=False):
        async with client.stream(method, path, params=params, json=payload,
                                 headers={"Authorization": f"Bearer {bearer}"}) as response:
            headers, status = response.headers, response.status_code
            if status == 429 or (status == 403 and ("retry-after" in headers or headers.get("x-ratelimit-remaining") == "0")):
                retry = headers.get("retry-after", "")
                reset = headers.get("x-ratelimit-reset", "")
                delay = int(retry) if re.fullmatch(r"[0-9]{1,10}", retry) else (
                    math.ceil(int(reset) - time.time()) if re.fullmatch(r"[0-9]{1,12}", reset) else MINUTE)
                delay = min(3600, max(1, delay))
                self._rate_limit_until = time.monotonic() + delay
                raise SourceRateLimited(delay)
            if status in (401, 403):
                self._token = None
            if status == 404 and missing_ok:
                return None, False
            if status != (201 if method == "POST" else 200):
                raise SourceUnavailable("GitHub Issues source did not return a successful response")
            # Ask for uncompressed bodies and reject unexpected encodings before allocating a decompressor.
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise SourceUnavailable("Unexpected GitHub response encoding")
            raw = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16_384):
                if len(raw) + len(chunk) > MAX_RESPONSE:
                    raise SourceUnavailable("GitHub response exceeds its size limit")
                raw.extend(chunk)
            more = re.search(r';\s*rel="next"', headers.get("link", "")) is not None
            return json.loads(raw, object_pairs_hook=parse_json_map, parse_constant=_json_constant), more
