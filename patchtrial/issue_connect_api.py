"""Opt-in public issue preview and single-use local benchmark approval."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field

from .fixtures import digest
from .issue_connect_replay import check_capture, known_plan
from .patch_lab_api import Input, read_input
from .public_issue import MAX_URL, PublicIssueError, parse_urls, public_issue
from .run_store import receipt_text, utc_now

SCHEMA = "patchtrial-public-issue-replay/v1"
ID = r"^[a-f0-9]{32}$"
SHA = r"^[a-f0-9]{64}$"
TTL = 600


class PreviewInput(Input):
    repository_url: str = Field(min_length=1, max_length=MAX_URL)
    issue_url: str = Field(min_length=1, max_length=MAX_URL)


class ApproveInput(Input):
    proposal_id: str = Field(pattern=ID)
    proposal_sha256: str = Field(pattern=SHA)


class ReplayInput(Input):
    approval_id: str = Field(pattern=ID)
    approval_sha256: str = Field(pattern=SHA)
    source: str = Field(min_length=1, max_length=20)
    candidate_commit: str = Field(pattern=r"^[a-f0-9]{40}$")


@dataclass(frozen=True)
class Decision:
    record: dict
    checksum: str
    expires: float

    @classmethod
    def new(cls, record):
        return cls(record, digest(record), monotonic() + TTL)

    def match(self, token, checksum):
        return (monotonic() < self.expires and self.record["id"] == token
                and self.checksum == checksum == digest(self.record))


def _journal(request: Request):
    store = getattr(request.app.state, "receipts", None)
    if store is None:
        raise HTTPException(503, "The private issue journal is unavailable.")
    path = Path(store.directory) / "public-issue-connect"
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if path.is_symlink() or not path.is_dir() or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise OSError("Unexpected journal state")
    except OSError as exc:
        raise HTTPException(503, "The private issue journal is unavailable.") from exc
    return path


def _save(journal, name, value):
    raw = receipt_text(value).encode("utf-8")
    try:
        with (journal / name).open("xb") as file:
            file.write(raw)
    except OSError as exc:
        raise HTTPException(503, "Could not save the private issue evidence.") from exc
    return sha256(raw).hexdigest()


def issue_connect_router(runtime):
    router = APIRouter(prefix="/api/issue-connect")
    gate = asyncio.Lock()
    proposal: Decision | None = None
    approval: Decision | None = None

    @router.get("")
    async def info():
        return {"enabled": True, "replay_available": runtime is not None}

    @router.post("/preview")
    async def preview(request: Request):
        nonlocal proposal, approval
        if gate.locked():
            raise HTTPException(409, "A local issue step is running. Wait for it to finish.")
        async with gate:
            # A new preview attempt revokes prior authority, even if the fetch fails.
            proposal = approval = None
            args = await read_input(request, PreviewInput)
            try:
                identity = parse_urls(args.repository_url, args.issue_url)
                issue = await public_issue(identity)
            except PublicIssueError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            plan = known_plan(issue)
            if plan is None:
                return {"status": "NEEDS_RECIPE", "issue": issue, "plan": None, "proposal_id": None, "proposal_sha256": None}
            # Description is intentionally excluded from persisted authority and all runtime input.
            enrollment = {key: issue[key] for key in ("github_id", "number", "repository", "url", "state", "updated_at")}
            proposal = Decision.new({"schema": SCHEMA, "id": uuid4().hex, "issue": enrollment, "plan": plan})
            return {"status": "PROPOSED", "issue": issue, "plan": plan,
                    "proposal_id": proposal.record["id"], "proposal_sha256": proposal.checksum}

    @router.post("/approve")
    async def approve(request: Request):
        nonlocal proposal, approval
        args = await read_input(request, ApproveInput)
        async with gate:
            if proposal is None or not proposal.match(args.proposal_id, args.proposal_sha256):
                raise HTTPException(409, "Approve the exact current reviewed plan. A metadata-only draft cannot run.")
            record = {"schema": SCHEMA, "id": uuid4().hex, "at": utc_now(), "action": "approve-local-reproduction-test",
                      "proposal_sha256": proposal.checksum, "proposal": proposal.record}
            checked = Decision.new(record)
            _save(_journal(request), f"{record['id']}-approval.json", record | {"approval_sha256": checked.checksum})
            approval, proposal = checked, None
            return {"approval_id": record["id"], "approval_sha256": checked.checksum, "sources": {
                "developer": {"available": runtime is not None, "candidate_commit": record["proposal"]["plan"]["reference_commit"],
                    "reason": "Use the existing reviewed, pinned upstream candidate; no model is called." if runtime is not None
                              else "The local Datasette runtime and reviewed Git objects are not configured."},
                "model": {"available": False, "reason": "PatchTrial generation is only supported for the separate bundled Nova Patch Lab."}}}

    @router.post("/replay")
    async def replay(request: Request):
        nonlocal approval
        args = await read_input(request, ReplayInput)
        async with gate:
            if approval is None or not approval.match(args.approval_id, args.approval_sha256):
                raise HTTPException(409, "No current matching approval; refresh and approve the exact plan before replay.")
            record, approval_sha = approval.record, approval.checksum
            enrolled = record["proposal"]
            plan = enrolled["plan"]
            if (runtime is None or args.source != "developer" or args.candidate_commit != plan["reference_commit"]
                    or digest(known_plan(enrolled["issue"])) != digest(plan)):
                raise HTTPException(409, "Only the available, exact reviewed developer candidate can run for this issue.")
            # Approval is single-use. Save the exact source decision before dispatch.
            approval = None
            receipt_id = uuid4().hex
            decision = {"schema": SCHEMA, "action": "replay-reviewed-public-issue", "receipt_id": receipt_id,
                        "approval_sha256": approval_sha, "source": args.source, "candidate_commit": args.candidate_commit}
            decision_sha = digest(decision)
            journal = _journal(request)
            _save(journal, f"{receipt_id}-decision.json", decision | {"decision_sha256": decision_sha})
            try:
                capture = await runtime(journal)
                result = check_capture(capture, plan)
            except Exception:
                capture = None
                result = {"status": "HOLD", "reason": "The fixed local comparison did not complete with valid evidence.",
                          "observed": None, "mcp_calls": None}
            receipt = {"schema": SCHEMA, "receipt_id": receipt_id, "recorded_at": utc_now(), "approval": record,
                       "approval_sha256": approval_sha, "decision": decision, "decision_sha256": decision_sha,
                       "model_calls": 0, "capture": capture, **result}
            checksum = _save(journal, f"{receipt_id}.json", receipt)
            return {**result, "receipt_id": receipt_id, "receipt_sha256": checksum,
                    "approval_sha256": approval_sha, "decision_sha256": decision_sha}

    @router.get("/receipts/{receipt_id}")
    async def download(receipt_id: str, request: Request):
        if re.fullmatch(ID, receipt_id) is None:
            raise HTTPException(404, "No such local issue receipt.")
        path = _journal(request) / f"{receipt_id}.json"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such local issue receipt.")
        with path.open("rb") as file:
            raw = file.read(270_337)
        if not 0 < len(raw) <= 270_336:
            raise HTTPException(503, "The local issue receipt has an unexpected size.")
        return Response(raw, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="issue-replay-{receipt_id}.json"'})

    return router
