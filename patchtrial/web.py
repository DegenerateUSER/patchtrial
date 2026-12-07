"""Loopback-only operator API for the PatchTrial demo."""
import asyncio
from base64 import b64encode
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from html.parser import HTMLParser
import json
import logging
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from .alerts import MAX_ALERT_BYTES, MalformedAlert, example_notification, parse_import
from .browser_session import BrowserSessions, login_fields
from .engine import run_trial
from .fixtures import CASES, MODE, Approval, Proposal, alert_for, approve, digest, propose
from .generate import OUTPUT
from .operators import Operators
from .planner import LocalPlanner, PlannerHold, PlannerUnavailable
from .run_store import RunStore, utc_now

if TYPE_CHECKING:
    from .issue_connect_replay import DatasetteRuntime
    from .patch_lab_provider import LocalPatchProvider
    from .repo_repro import Runtime as ReproductionRuntime
    from .self_host_api import SelfHostConfig
    from .team_api import TeamService

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "frontend" / "out"
SCOPE = "trusted-local-synthetic"
LOGGER = logging.getLogger("uvicorn.error")
ALERT_READ_TIMEOUT_SECONDS = 5
POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
          "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class ExportedScripts(HTMLParser):
    """Read Next's inline hydration scripts from the trusted, compiled entrypoint."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.body: list[str] | None = None
        self.hashes: set[str] = set()

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not any(name == "src" for name, _ in attrs):
            self.body = []

    def handle_data(self, data):
        if self.body is not None:
            self.body.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.body is not None:
            digest = b64encode(sha256("".join(self.body).encode("utf-8")).digest()).decode("ascii")
            self.hashes.add(f"'sha256-{digest}'")
            self.body = None


def exported_policy(page: str) -> str:
    scripts = ExportedScripts()
    scripts.feed(page)
    scripts.close()
    rule = "script-src 'self'"
    return POLICY.replace(rule, " ".join([rule, *sorted(scripts.hashes)]), 1)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProposeInput(Input):
    case_id: str = Field(min_length=1, max_length=40)


class ApproveInput(Input):
    proposal_id: str = Field(min_length=1, max_length=80)
    proposal_sha256: str = Field(min_length=1, max_length=80)


class TrialInput(Input):
    approval_id: str = Field(min_length=1, max_length=80)


@dataclass
class Review:
    proposal: tuple[str, Proposal] | None = None
    approval: tuple[str, str, str, Approval] | None = None


def release_identity(console_dir: Path):
    files = [*(ROOT / "patchtrial").glob("*.py"), *(ROOT / "sandbox_app").rglob("*.py"), OUTPUT]
    runner = {str(path.relative_to(ROOT)): sha256(path.read_bytes()).hexdigest() if path.is_file() else None
              for path in files}
    page = console_dir / "index.html"
    return {"runner_sha256": digest(runner),
            "console_index_sha256": sha256(page.read_bytes()).hexdigest() if page.is_file() else None}


def create_app(*, planner: LocalPlanner | None = None, console_dir: Path = CONSOLE,
               state_dir: Path | None = None, operators: Operators | None = None,
               team: "TeamService | None" = None, patch_lab: bool = False,
               patch_provider: "LocalPatchProvider | None" = None, issue_connect: bool = False,
               issue_runtime: "DatasetteRuntime | None" = None, self_host: "SelfHostConfig | None" = None,
               reproduction: "ReproductionRuntime | None" = None) -> FastAPI:
    if team is not None and (operators is None or state_dir is None or planner is not None):
        raise ValueError("Team mode requires named operators and explicit durable state, and does not support model planning")
    if (patch_lab and (team is not None or planner is not None or (operators is not None and self_host is None))
            or patch_provider is not None and not patch_lab):
        raise ValueError("The Nova Patch Lab is opt-in and separate from team and model planning modes")
    if ((issue_connect and (team is not None or operators is not None or planner is not None))
            or (issue_runtime is not None and not issue_connect)):
        raise ValueError("Public issue connect is opt-in and separate from team, operator and model planning modes")
    if self_host is not None and (state_dir is None or team is not None or planner is not None or issue_connect):
        raise ValueError("Self-host requires its own state and is separate from the guided opt-in runners and team mode")
    if self_host is not None and self_host.github.mode != "anonymous" and operators is None:
        raise ValueError("Use local console sign-in for authenticated GitHub reads")
    if reproduction is not None and self_host is None:
        raise ValueError("The generic reproduction lane is a self-host opt-in with its own private state")

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as resources:
            folder = state_dir
            if folder is None:
                folder = Path(resources.enter_context(TemporaryDirectory(prefix="patchtrial-console-")))
            try:
                app.state.receipts = resources.enter_context(RunStore(folder).open())
                if team is not None:
                    await resources.enter_async_context(team.open(folder))
                yield
            finally:
                app.state.receipts = None

    app = FastAPI(title="PatchTrial", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    if team is not None:
        app.include_router(team.router())
    if patch_lab:
        from .patch_lab_api import patch_lab_router

        app.include_router(patch_lab_router(patch_provider))
    if issue_connect:
        from .issue_connect_api import issue_connect_router

        app.include_router(issue_connect_router(issue_runtime))
    if self_host is not None:
        from .self_host_api import self_host_router
        from .self_host_connect import github_connect_router

        app.include_router(github_connect_router(self_host.github))
        app.include_router(self_host_router(self_host))
    if reproduction is not None:
        from .repo_repro_api import reproduction_router

        app.include_router(reproduction_router(reproduction))
    assets = console_dir / "_next" / "static"
    if assets.is_dir():
        app.mount("/_next/static", StaticFiles(directory=assets), name="next-assets")
    reviews: dict[str | None, Review] = {}
    sessions = BrowserSessions()
    busy = False
    mode = MODE if planner is None else planner.mode
    scope = SCOPE if operators is None else "authenticated-synthetic"

    def review_for(request: Request):
        return reviews.setdefault(request.state.operator, Review())

    @contextmanager
    def receipts():
        store = getattr(app.state, "receipts", None)
        if store is None:
            raise HTTPException(503, "The run journal is not open")
        try:
            yield store
        except (OSError, sqlite3.Error) as exc:
            LOGGER.error("Run journal unavailable: %s", type(exc).__name__)
            raise HTTPException(503, "Could not access the run journal. No unrecorded verification is returned.") from exc

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        site = request.headers.get("sec-fetch-site")
        browser = site is not None or "sec-fetch-mode" in request.headers
        path = request.url.path
        if request.method == "POST" and ((origin is not None and origin != expected)
                                         or site not in (None, "none", "same-origin")):
            return JSONResponse({"detail": "Use the local same-origin console"}, status_code=403)
        request.state.operator = None
        if operators is not None:
            values = request.headers.getlist("authorization")
            authorization = values[0] if len(values) == 1 else ""
            name = sessions.authenticate(authorization, expected)
            if name is None and not browser:
                name = operators.authenticate(authorization)
            request.state.operator = name
            # Only the compiled browser shell and its static assets are public.
            # All workspace and receipt data still come from protected API routes.
            shell = browser and request.method in ("GET", "HEAD") and (path == "/" or path.startswith("/_next/static/"))
            if name is None and not shell and path not in ("/api/health", "/api/session"):
                headers = {"Cache-Control": "no-store"}
                if not browser:
                    headers["WWW-Authenticate"] = 'Basic realm="PatchTrial", charset="UTF-8"'
                return JSONResponse({"detail": "An operator credential is required"}, status_code=401, headers=headers)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Content-Security-Policy", POLICY)
        return response

    @app.get("/api/session")
    async def session_info(request: Request):
        return {"required": operators is not None, "signed_in": request.state.operator is not None}

    @app.post("/api/session")
    async def sign_in(request: Request):
        if operators is None:
            raise HTTPException(404, "Reviewer sign-in is unavailable.")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if request.headers.get("origin") != expected:
            raise HTTPException(403, "Use the local same-origin console.")
        name, password = await login_fields(request)
        if not operators.authenticate_credentials(name, password):
            raise HTTPException(401, "Reviewer name or password is incorrect.")
        return {"token": sessions.issue(name, expected)}

    @app.post("/api/session/logout", status_code=204)
    async def sign_out(request: Request):
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if request.headers.get("origin") != expected:
            raise HTTPException(403, "Use the local same-origin console.")
        sessions.revoke(request.headers.get("authorization", ""))
        return Response(status_code=204)

    @app.get("/")
    async def index():
        try:
            page = (console_dir / "index.html").read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise HTTPException(503, "Build the Next.js console with npm ci and npm run build in frontend, then restart the local server. The CLI demo remains available.") from exc
        return HTMLResponse(page, headers={"Content-Security-Policy": exported_policy(page)})

    @app.get("/api/cases")
    async def cases():
        return {"mode": mode, "cases": [asdict(case) for case in CASES.values()],
                "alert_example": example_notification()}

    @app.get("/api/health")
    async def health():
        return {"status": "LIVE", "scope": scope}

    @app.get("/api/ready")
    async def ready():
        with receipts() as store:
            store.get("0" * 32)
        checks = {"journal": True, "console": (console_dir / "index.html").is_file()
                  and any(assets.rglob("*.js")), "synapse_entrypoint": OUTPUT.is_file()}
        available = all(checks.values())
        return JSONResponse({"status": "READY" if available else "NOT_READY", "scope": scope,
                             "checks": checks, "shared_beta": "NOT_ENABLED"},
                            status_code=200 if available else 503)

    @app.get("/api/runs")
    async def recent_runs():
        with receipts() as store:
            return {"runs": store.recent()}

    def read_run(run_id: str):
        if len(run_id) != 32 or any(char not in "0123456789abcdef" for char in run_id):
            raise HTTPException(404, "Unknown run")
        with receipts() as store:
            text = store.get(run_id)
        if text is None:
            raise HTTPException(404, "Unknown run")
        return text.encode("utf-8")

    @app.get("/api/runs/{run_id}")
    async def run_receipt(run_id: str):
        return Response(read_run(run_id), media_type="application/json")

    @app.get("/api/runs/{run_id}/download")
    async def download(run_id: str):
        content = read_run(run_id)
        if json.loads(content)["status"] == "RUNNING":
            raise HTTPException(409, "Wait for the run to finish")
        return Response(content, media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="patchtrial-{run_id}.json"',
            "X-Receipt-SHA256": sha256(content).hexdigest(),
        })

    @app.get("/api/approvals/recent")
    async def recent_approvals():
        if operators is None:
            raise HTTPException(404, "Operator approval audit is unavailable in the demo")
        with receipts() as store:
            return {"approvals": store.recent_approvals()}

    @contextmanager
    def proposal_slot(review: Review):
        nonlocal busy
        if busy:
            raise HTTPException(409, "The console is busy")
        review.proposal, review.approval = None, None
        busy = True
        try:
            yield
        finally:
            busy = False

    async def prepare(proposal: Proposal, review: Review):
        explanation = "Replay the referenced activation twice from the same starting snapshot; verify one active workspace owned by this customer after each attempt."
        if planner is not None:
            try:
                selection = await asyncio.to_thread(planner.select, proposal.case)
                explanation = selection.reason
            except PlannerHold as exc:
                raise HTTPException(422, str(exc)) from exc
            except PlannerUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
        proposal_id = uuid4().hex
        review.proposal = proposal_id, proposal
        return {"proposal_id": proposal_id, "proposal_sha256": proposal.digest, "mode": mode,
                "case": asdict(proposal.case), "expected": asdict(proposal.expected),
                "alert": alert_for(proposal.case, proposal.alert_fingerprint),
                "explanation": explanation,
                "status": "PROPOSED"}

    @app.post("/api/proposals")
    async def proposals(body: ProposeInput, request: Request):
        review = review_for(request)
        with proposal_slot(review):
            try:
                proposal = propose(body.case_id)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from exc
            return await prepare(proposal, review)

    @app.post("/api/alert-proposals")
    async def alert_proposals(request: Request):
        review = review_for(request)
        with proposal_slot(review):
            if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
                raise HTTPException(415, "Use application/json for a pasted demo alert")
            raw = bytearray()
            try:
                async with asyncio.timeout(ALERT_READ_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > MAX_ALERT_BYTES:
                            raise HTTPException(413, "The demo alert exceeds 16 KiB")
                        raw.extend(chunk)
            except TimeoutError as exc:
                raise HTTPException(408, "Timed out reading the pasted demo alert") from exc
            except ClientDisconnect as exc:
                raise HTTPException(400, "The demo alert upload was interrupted") from exc
            try:
                proposal = parse_import(raw)
            except MalformedAlert as exc:
                raise HTTPException(400, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return await prepare(proposal, review)

    @app.post("/api/approvals")
    async def approvals(body: ApproveInput, request: Request):
        review = review_for(request)
        if busy or review.proposal is None or review.proposal[0] != body.proposal_id:
            raise HTTPException(409, "The proposal is no longer available for review")
        try:
            approval = approve(review.proposal[1], body.proposal_sha256)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        approval_id = uuid4().hex
        approved_at = utc_now()
        if request.state.operator is not None:
            with receipts() as store:
                store.record_approval(approval_id, request.state.operator, approved_at,
                                      approval.proposal.digest, approval.digest)
        review.approval = approval_id, body.proposal_id, approved_at, approval
        return {"approval_id": approval_id, "proposal_id": body.proposal_id,
                "expected": asdict(approval.proposal.expected), "status": "APPROVED"}

    @app.post("/api/trials")
    async def trials(body: TrialInput, request: Request):
        nonlocal busy
        review = review_for(request)
        if busy or review.approval is None or review.approval[0] != body.approval_id:
            raise HTTPException(409, "A current, locked approval is required and only one trial can run at a time")
        approval_id, proposal_id, approved_at, approval = review.approval
        proposal = approval.proposal
        source = alert_for(proposal.case, proposal.alert_fingerprint)
        run_id = uuid4().hex
        with receipts() as store:
            record = {"schema": "patchtrial-run/v1", "scope": scope, "run_id": run_id,
                      "case": asdict(proposal.case), "expected": asdict(proposal.expected),
                      "approval": {"kind": "local-console", "approval_id": approval_id,
                                   "proposal_id": proposal_id, "approved_at": approved_at,
                                   "proposal_sha256": proposal.digest, "approval_sha256": approval.digest},
                      "mode": mode, "alert": source, "release": release_identity(console_dir),
                      "status": "RUNNING", "started_at": utc_now(), "finished_at": None,
                      "result": None, "reason": None}
            if request.state.operator is not None:
                record["approval"].update(kind="operator-console", operator=request.state.operator)
            store.start(record)
        review.approval = None
        busy = True
        task = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(run_trial(approval))))

        def idle(done):
            nonlocal busy
            if not done.cancelled():
                done.exception()
            busy = False

        task.add_done_callback(idle)
        try:
            evidence = await asyncio.shield(task)
        except (asyncio.CancelledError, Exception) as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            with receipts() as store:
                store.finish(record, reason="REQUEST_CANCELLED" if cancelled else "RUNNER_FAILED")
            if cancelled:
                raise
            LOGGER.error("Run %s stopped: %s", run_id, type(exc).__name__)
            raise HTTPException(503, "Run stopped before verification. See recent run receipts.") from exc
        result = {**evidence, "run_id": run_id, "mode": mode, "alert": source}
        with receipts() as store:
            store.finish(record, result=result)
        LOGGER.info("Run %s %s (%s)", run_id, result["status"], proposal.case.id)
        return result

    @app.post("/api/reset")
    async def reset(request: Request):
        if busy:
            raise HTTPException(409, "Wait for the running trial to finish before resetting")
        reviews.pop(request.state.operator, None)
        return {"status": "RESET"}

    return app
