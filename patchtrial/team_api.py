"""Opt-in one-team issue review and fixed functional job API."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from threading import Event
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .fixtures import digest
from .offline_receipt import ReceiptCheckError, check_journal_receipt
from .pr_issue_enrollment import CASE_ID as DATASETTE_SORT_CASE, SOURCE_KIND as SNAPSHOT_KIND, datasette_snapshot_source
from .pr_review import ACTIVE_CASES, PRReviewRunner, receipt_format, review_digest
from .pr_synapse import CatalogChanged, CatalogError, DiscoveryUnavailable, require_catalog
from .run_store import utc_now
from .team_config import PositiveID, ReviewedReplay, TeamConfig
from .team_github import GitHubIssues, SourceRateLimited, SourceUnavailable
from .team_store import TeamStore
from .team_worker import PodmanWorker, WorkerError, review_case, verify_job


LOG = logging.getLogger(__name__)
SCOPE = "team-curated-functional"
HEX_ID = re.compile(r"[0-9a-f]{32}\Z")
REVIEW_TTL = 15 * 60
Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Select(Input):
    issue_number: PositiveID
    candidate: Literal["fix", "noop"] = "fix"
    source: Literal["github-issues", "github-issue-snapshot"] = "github-issues"


class Approve(Input):
    proposal_id: Identifier
    proposal_sha256: SHA256


class Trial(Input):
    approval_id: Identifier


@dataclass(frozen=True)
class Proposal:
    id: str
    sha256: str
    source: dict
    review: dict
    enrollment: ReviewedReplay
    expires: float


@dataclass
class ActiveRun:
    stop: Event
    reason: str | None = None
    task: asyncio.Task | None = None

    def cancel(self, reason):
        if self.reason is None:
            self.reason = reason
            self.stop.set()


class TeamService:
    def __init__(self, config: TeamConfig, *, source=None, worker=None, workers=None,
                 pr_runner: PRReviewRunner | None = None):
        self.config = config
        app = config.github_app
        self.source = source if source is not None else GitHubIssues(
            config.repository, config.repository_id, app.installation_id, app.client_id, Path(app.private_key_file))
        self.enrollments = {item.number: item for item in config.replays}
        self.snapshot_enrollment: tuple[ReviewedReplay, dict] | None = None
        if config.canonical_datasette:
            snapshot = datasette_snapshot_source(config.team_id)
            self.snapshot_enrollment = (
                ReviewedReplay(number=snapshot["number"], github_id=snapshot["github_id"], case_id=DATASETTE_SORT_CASE),
                snapshot,
            )
        self.pr_runner = pr_runner
        self.source_is_fixture = source is not None
        cases = {item.case_id for item in self.enrollments.values()} - ACTIVE_CASES
        if worker is not None:
            if workers is not None or len(cases) != 1:
                raise ValueError("A single injected worker requires one reviewed case")
            workers = {next(iter(cases)): worker}
        if workers is not None and set(workers) != cases:
            raise ValueError("Injected workers must match the reviewed cases")
        self.workers = dict(workers) if workers is not None else {
            item.case_id: PodmanWorker(item.worker_image_id, config.team_id, item.case_id, shared_slot=config.version == 2)
            for item in self.enrollments.values() if item.case_id in cases
        }
        self.proposals: dict[str, Proposal] = {}
        self.approvals: dict[str, tuple[dict, Proposal]] = {}
        self.store: TeamStore | None = None
        self.active: ActiveRun | None = None
        self.editing = False
        self.stopping = False
        self.journal_faulted = False
        self.worker_cleanup_failed = False
        self.probes: dict[str, asyncio.Task] = {}
        self.last_probes: dict[str, tuple[float, dict]] = {}

    @asynccontextmanager
    async def open(self, directory: Path):
        config = self.config
        with TeamStore(directory / "team", config.team_id, config.repository, config.repository_id).open() as store:
            self.store = store
            self.proposals.clear()
            self.approvals.clear()
            self.stopping = self.journal_faulted = self.editing = False
            self.worker_cleanup_failed = False
            self.probes.clear()
            self.last_probes.clear()
            try:
                yield
            finally:
                self.stopping = True
                if self.active is not None:
                    self.active.cancel("SERVER_SHUTDOWN")
                pending = list(self.probes.values())
                if self.active is not None and self.active.task is not None:
                    pending.append(self.active.task)
                cancellation = None
                # Retain the journal lock through worker teardown and terminal recording.
                with CancelScope(shield=True):
                    while any(not task.done() for task in pending):
                        try:
                            await asyncio.wait(pending)
                        except asyncio.CancelledError as exc:
                            cancellation = exc
                self.store = None
                if cancellation is not None:
                    raise cancellation

    def operator(self, request: Request):
        name = getattr(request.state, "operator", None)
        if name not in self.config.operator_names:
            raise HTTPException(403, "A provisioned team operator is required")
        return name

    @contextmanager
    def journal(self, *, writing=False):
        if self.store is None:
            raise HTTPException(503, "The team journal is not open")
        try:
            yield self.store
        except Exception as exc:
            if writing:
                self.journal_faulted = True
            LOG.error("Team journal error: %s", type(exc).__name__)
            raise HTTPException(503, "The team journal could not record or read evidence") from exc

    @contextmanager
    def review_slot(self):
        if self.stopping or self.journal_faulted or self.store is None:
            raise HTTPException(503, "Team journal or server unavailable; recover before trying again")
        if self.active is not None or self.editing:
            raise HTTPException(409, "A team review or trial is already in progress")
        self.editing = True
        try:
            yield
        finally:
            self.editing = False

    def _worker_block(self) -> dict[str, str] | None:
        if self.stopping or self.journal_faulted or self.store is None:
            return {"status": "UNAVAILABLE", "reason": "TEAM_JOURNAL_OR_SERVER_UNAVAILABLE"}
        if self.worker_cleanup_failed:
            return {"status": "UNAVAILABLE", "reason": "CONTAINER_CLEANUP_FAILED"}
        if self.active is not None:
            return {"status": "UNAVAILABLE", "reason": "TRIAL_RUNNING"}
        return None

    async def worker_status(self, enrollment: ReviewedReplay | None, *, fresh=False):
        if (blocked := self._worker_block()) is not None:
            return blocked
        if enrollment is None:
            return {"status": "UNAVAILABLE", "reason": "NO_REVIEWED_ISSUE"}
        if enrollment.case_id in ACTIVE_CASES:
            if self.pr_runner is None:
                return {"status": "UNAVAILABLE", "reason": "SYNAPSE_REVIEW_RUNTIME_NOT_CONFIGURED"}
            return self.pr_runner.status(enrollment.case_id)
        if enrollment.worker_image_id is None:
            return {"status": "UNAVAILABLE", "reason": "WORKER_IMAGE_NOT_CONFIGURED"}
        case = enrollment.case_id
        last = self.last_probes.get(case)
        if not fresh and last and monotonic() - last[0] < 5:
            return last[1]

        async def check():
            try:
                status = await asyncio.to_thread(self.workers[case].status)
            except Exception as exc:
                LOG.error("Team worker readiness failed: %s", type(exc).__name__)
                status = {"status": "UNAVAILABLE", "reason": "WORKER_PREFLIGHT_FAILED"}
            if self._worker_block() is None:
                self.last_probes[case] = monotonic(), status
            return status

        probe = self.probes.get(case)
        if probe is None or probe.done():
            probe = self.probes[case] = asyncio.create_task(check())
        await asyncio.wait((probe,))
        return self._worker_block() or probe.result()

    async def source_read(self, fn, value):
        try:
            return await fn(value)
        except SourceRateLimited as exc:
            raise HTTPException(429, "GitHub Issues is temporarily rate limited",
                                headers={"Retry-After": str(exc.retry_after)}) from exc
        except SourceUnavailable as exc:
            raise HTTPException(503, "GitHub Issues source is unavailable") from exc

    def public_issue(self, issue):
        curated = self.config.curated(issue["number"], issue["id"])
        return {**{key: issue[key] for key in ("number", "title", "state", "url", "updated_at")},
                "eligibility": "CURATED" if curated else "METADATA_ONLY",
                **({"case_id": self.enrollments[issue["number"]].case_id} if curated else {})}

    def provenance(self, issue):
        return {"kind": "github-issue", "team_id": self.config.team_id, "repository": self.config.repository,
                "repository_id": self.config.repository_id, "github_id": issue["id"], "fetched_at": utc_now(),
                **{key: issue[key] for key in ("number", "title", "state", "url", "updated_at")}}

    async def select_issue(self, body: Select):
        # An issue number is scoped to its source. Never treat a failed
        # tracking lookup as a reason to try the official snapshot, or vice versa.
        if body.source == SNAPSHOT_KIND:
            if self.snapshot_enrollment is not None:
                reviewed, snapshot = self.snapshot_enrollment
                if body.issue_number == reviewed.number:
                    return reviewed, snapshot.copy()
            raise HTTPException(409, "This issue has no reviewed GitHub issue snapshot")
        reviewed = self.enrollments.get(body.issue_number)
        if reviewed is None:
            raise HTTPException(409, "This issue has no reviewed functional recipe")
        issue = await self.source_read(self.source.get_issue, body.issue_number)
        if issue is None:
            raise HTTPException(404, "Issue not found in the configured repository")
        if (issue["number"], issue["id"]) != (reviewed.number, reviewed.github_id):
            raise HTTPException(409, "GitHub issue identity does not match the reviewed issue")
        source = self.provenance(issue)
        if reviewed.case_id in ACTIVE_CASES and self.source_is_fixture:
            source["kind"] = "local-qa-fixture"
        return reviewed, source

    async def run(self, record, active, owner):
        result = None
        stopped = None
        try:
            case = record["case"]["id"]
            # No new probes start during an active trial. Let an existing probe
            # for this slot release the worker lock before starting the replay.
            probe = self.probes.get(case)
            if probe is not None and not probe.done():
                await asyncio.wait((probe,))
            if case in ACTIVE_CASES:
                if self.pr_runner is None:
                    raise WorkerError("SYNAPSE_REVIEW_RUNTIME_NOT_CONFIGURED")
                review = record["review"]
                verdict = await self.pr_runner.run(review, review_digest(review), stop=active.stop)
            else:
                observed = await asyncio.to_thread(self.workers[case].observe, record["run_id"], active.stop)
                verdict = verify_job(observed, case)
            result = {**verdict, "run_id": record["run_id"]}
        except WorkerError as exc:
            code = getattr(exc, "reason", "")
            stopped = code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", code) else "WORKER_FAILED"
            if stopped == "CONTAINER_CLEANUP_FAILED":
                self.worker_cleanup_failed = True
                self.last_probes.clear()
        except Exception as exc:
            LOG.error("Team worker failed: %s", type(exc).__name__)
            stopped = "WORKER_FAILED"
        if owner is not None and owner.cancelling():
            active.cancel("REQUEST_CANCELLED")
        interrupted = active.reason or stopped
        try:
            with self.journal(writing=True) as store:
                store.finish(record, result=None if interrupted else result, reason=interrupted)
        except HTTPException:
            return None
        return result if interrupted is None else None

    def read_run(self, run_id):
        if not HEX_ID.fullmatch(run_id):
            raise HTTPException(404, "Unknown run")
        with self.journal() as store:
            raw = store.get(run_id)
        if raw is None:
            raise HTTPException(404, "Unknown run")
        return raw.encode()

    def router(self):
        router = APIRouter(prefix="/api/team", dependencies=[Depends(self.operator)])
        config = self.config

        @router.get("")
        async def info():
            identity = {"team_id": config.team_id, "repository": config.repository, "source": "github-issues"}
            if config.version == 1 and self.snapshot_enrollment is None:
                return {**identity, "worker": await self.worker_status(next(iter(self.enrollments.values()), None))}
            cases = [{"issue_number": item.number, "case_id": item.case_id, "worker": await self.worker_status(item)}
                     for item in self.enrollments.values()]
            if self.snapshot_enrollment is not None:
                item, snapshot = self.snapshot_enrollment
                cases.append({"issue_number": item.number, "case_id": item.case_id, "source": SNAPSHOT_KIND,
                              "repository": snapshot["repository"], "repository_id": snapshot["repository_id"],
                              "url": snapshot["url"], "worker": await self.worker_status(item)})
            # A later probe may have yielded while a trial occupied the shared
            # slot. Publish one global gate for the whole response, not stale
            # readiness from whichever case was probed first.
            if (blocked := self._worker_block()) is not None:
                for item in cases:
                    item["worker"] = blocked
                aggregate = blocked
            else:
                aggregate = next((item["worker"] for item in cases if item["worker"]["status"] == "READY"),
                                 {"status": "UNAVAILABLE", "reason": "NO_REVIEWED_WORKER_READY"})
            return {**identity, "worker": aggregate, "reviewed_cases": cases}

        @router.get("/issues")
        async def issues(page: Annotated[int, Query(ge=1, le=10)] = 1):
            rows, more = await self.source_read(self.source.list_issues, page)
            return {"repository": config.repository, "issues": [self.public_issue(row) for row in rows],
                    "page": page, "has_more": more and page < 10}

        @router.post("/proposals")
        async def select(body: Select, operator: Annotated[str, Depends(self.operator)]):
            with self.review_slot():
                self.proposals.pop(operator, None)
                self.approvals.pop(operator, None)
                reviewed, source = await self.select_issue(body)
                if reviewed.case_id in ACTIVE_CASES:
                    status = await self.worker_status(reviewed)
                    if self.pr_runner is None or status["status"] != "READY":
                        raise HTTPException(503, status["reason"])
                    try:
                        review = await self.pr_runner.review(reviewed.case_id, body.candidate)
                    except DiscoveryUnavailable:
                        raise HTTPException(503, "SYNAPSE_DISCOVERY_UNAVAILABLE") from None
                else:
                    if body.candidate != "fix":
                        raise HTTPException(409, "No reviewed no-op is enrolled for this case")
                    review = review_case(reviewed.worker_image_id, reviewed.case_id)
                proposal_id = uuid4().hex
                proposal_sha256 = digest({"schema": "patchtrial-team-proposal/v1", "proposal_id": proposal_id,
                                          "operator": operator, "source": source, "review": review})
                self.proposals[operator] = Proposal(proposal_id, proposal_sha256, source, review, reviewed, monotonic() + REVIEW_TTL)
                return {"status": "PROPOSED", "proposal_id": proposal_id, "proposal_sha256": proposal_sha256,
                        "source": source, "review": review}

        @router.post("/approvals")
        async def approve(body: Approve, operator: Annotated[str, Depends(self.operator)]):
            with self.review_slot():
                proposal = self.proposals.get(operator)
                if (proposal is None or monotonic() >= proposal.expires or
                        (proposal.id, proposal.sha256) != (body.proposal_id, body.proposal_sha256)):
                    raise HTTPException(409, "Review the current pinned proposal before approving")
                status = await self.worker_status(proposal.enrollment, fresh=True)
                if status["status"] != "READY" or self.stopping:
                    detail = status["reason"] if proposal.enrollment.case_id in ACTIVE_CASES else "The pinned isolated worker is unavailable"
                    raise HTTPException(503, detail)
                if proposal.enrollment.case_id in ACTIVE_CASES:
                    if self.pr_runner is None:
                        raise HTTPException(503, "SYNAPSE_REVIEW_RUNTIME_NOT_CONFIGURED")
                    try:
                        live = await self.pr_runner.synapse.review(proposal.enrollment.case_id)
                        require_catalog(proposal.review["discovery"], live)
                    except DiscoveryUnavailable:
                        del self.proposals[operator]
                        raise HTTPException(503, "SYNAPSE_DISCOVERY_UNAVAILABLE") from None
                    except CatalogError:
                        del self.proposals[operator]
                        raise HTTPException(409, "STALE_SYNAPSE_CATALOG: Review the refreshed tool catalog") from None
                if monotonic() >= proposal.expires:
                    raise HTTPException(409, "Review the current pinned proposal before approving")
                approval = {"kind": "team-operator", "approval_id": uuid4().hex, "operator": operator,
                            "proposal_id": proposal.id, "proposal_sha256": proposal.sha256, "approved_at": utc_now()}
                approval["approval_sha256"] = digest(approval)
                with self.journal(writing=True) as store:
                    store.approve_team(approval, proposal.source, proposal.review)
                del self.proposals[operator]
                self.approvals[operator] = approval, proposal
                return {"status": "APPROVED", **{key: approval[key] for key in
                        ("approval_id", "proposal_id", "proposal_sha256", "approved_at")}}

        @router.get("/approvals/recent")
        async def audit():
            with self.journal() as store:
                return {"approvals": store.team_approvals()}

        @router.post("/trials")
        async def trial(body: Trial, operator: Annotated[str, Depends(self.operator)]):
            with self.review_slot():
                if self.worker_cleanup_failed:
                    raise HTTPException(503, "Worker cleanup was not confirmed; check the worker before restarting the console")
                entry = self.approvals.get(operator)
                if entry is None or body.approval_id != entry[0]["approval_id"] or monotonic() >= entry[1].expires:
                    raise HTTPException(409, "A current one-use approval is required")
                approval, proposal = entry
                run_id = uuid4().hex
                if proposal.enrollment.case_id in ACTIVE_CASES:
                    schema, scope = receipt_format(proposal.review)
                else:
                    schema, scope = "patchtrial-team-run/v1", SCOPE
                record = {"schema": schema, "scope": scope, "run_id": run_id,
                          "case": {"id": proposal.enrollment.case_id}, "source": proposal.source, "review": proposal.review,
                          "approval": approval, "status": "RUNNING", "started_at": utc_now(),
                          "finished_at": None, "result": None, "reason": None}
                with self.journal(writing=True) as store:
                    store.start_team(record)
                del self.approvals[operator]
                active = self.active = ActiveRun(stop=Event())
                self.last_probes.clear()
                active.task = task = asyncio.create_task(self.run(record, active, asyncio.current_task()))

                def idle(done):
                    if not done.cancelled():
                        done.exception()
                    self.active = None

                task.add_done_callback(idle)
            try:
                await asyncio.wait((task,))
                result = task.result()
            except asyncio.CancelledError:
                active.cancel("REQUEST_CANCELLED")
                raise
            if result is None:
                raise HTTPException(503, "No verification was recorded; check the run receipt",
                                    headers={"X-PatchTrial-Run-ID": run_id})
            return {key: result[key] for key in ("run_id", "status", "reason", "checks")}

        @router.get("/runs")
        async def runs():
            with self.journal() as store:
                return {"runs": store.recent()}

        @router.get("/runs/{run_id}")
        async def receipt(run_id: str):
            return Response(self.read_run(run_id), media_type="application/json")

        @router.get("/runs/{run_id}/pr-summary")
        async def pr_summary(run_id: str):
            raw = self.read_run(run_id)
            try:
                checked = await asyncio.to_thread(check_journal_receipt, raw)
            except ReceiptCheckError:
                raise HTTPException(409, "The saved receipt could not be recomputed offline; no summary was produced") from None
            if checked.run_id != run_id:
                raise HTTPException(409, "The saved receipt ID did not match; no summary was produced")
            return {"markdown": checked.markdown}

        @router.get("/runs/{run_id}/download")
        async def download(run_id: str):
            raw = self.read_run(run_id)
            if json.loads(raw)["status"] == "RUNNING":
                raise HTTPException(409, "Wait for the run to finish")
            return Response(raw, media_type="application/json", headers={
                "Content-Disposition": f'attachment; filename="patchtrial-team-{run_id}.json"',
                "X-Receipt-SHA256": sha256(raw).hexdigest(),
            })

        return router
