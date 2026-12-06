"""Short-lived, origin-bound session tokens for the private browser console."""

import asyncio
from hashlib import sha256
import json
import re
from secrets import token_urlsafe
from time import monotonic

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from .operators import parse_json_map


SESSION_TTL = 4 * 60 * 60
MAX_SESSIONS = 256
MAX_LOGIN_BYTES = 2_048
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


class BrowserSessions:
    def __init__(self):
        self._entries: dict[bytes, tuple[str, str, float]] = {}

    def issue(self, name: str, origin: str) -> str:
        now = monotonic()
        self._entries = {key: entry for key, entry in self._entries.items() if entry[2] > now}
        if len(self._entries) >= MAX_SESSIONS:
            self._entries.pop(next(iter(self._entries)))
        token = token_urlsafe(32)
        self._entries[_key(token)] = (name, origin, now + SESSION_TTL)
        return token

    def authenticate(self, authorization: str, origin: str) -> str | None:
        token = _bearer(authorization)
        entry = self._entries.get(_key(token)) if token else None
        if entry is None:
            return None
        name, allowed_origin, expires = entry
        if expires <= monotonic():
            self.revoke(authorization)
            return None
        return name if origin == allowed_origin else None

    def revoke(self, authorization: str) -> None:
        token = _bearer(authorization)
        if token:
            self._entries.pop(_key(token), None)


def _bearer(header: str) -> str | None:
    scheme, _, token = header.partition(" ")
    return token if scheme.lower() == "bearer" and TOKEN.fullmatch(token) else None


def _key(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


async def login_fields(request: Request) -> tuple[str, str]:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Sign in from the PatchTrial console.")
    raw = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_LOGIN_BYTES:
                    raise HTTPException(413, "Sign-in request is too large.")
                raw.extend(chunk)
        fields = json.loads(raw, object_pairs_hook=parse_json_map)
    except (ValueError, TimeoutError, RecursionError, ClientDisconnect):
        raise HTTPException(400, "Sign-in request could not be read.") from None
    if type(fields) is not dict or fields.keys() != {"name", "password"}:
        raise HTTPException(400, "Enter your reviewer name and password.")
    name, password = fields["name"], fields["password"]
    if not isinstance(name, str) or not isinstance(password, str) or not 1 <= len(name) <= 40 or len(password) != 64:
        raise HTTPException(401, "Reviewer name or password is incorrect.")
    return name, password
