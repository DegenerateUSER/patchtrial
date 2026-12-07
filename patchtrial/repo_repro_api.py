"""Single-use approval and evidence for one staged public functional case."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from time import monotonic
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field

from . import self_host_model
from .benchmark_verdict import loads_evidence_json
from .fixtures import digest
from .patch_lab_api import Input, RUN_ID, SHA, read_input
from .public_issue import MAX_URL, PublicIssueError, issue_metadata, parse_urls
from .repo_repro import KIND, OUT_OF_SCOPE, Runtime, check_trace, context_files, model_patch, model_plan, review_candidate, validate_plan, wire
from .run_store import receipt_text, utc_now
from .self_host_github import GitHubSource

SCHEMA = "patchtrial-repository-reproduction/v1"
PREFIX = "/api/self-host/reproduction"
TTL = 1200
MAX_ATTEMPTS = 2
MAX_RECEIPT = 512 * 1024
SECURITY_LABEL = re.compile(r"\b(?:security|vulnerabilit\w*|exploit\w*|cve|ghsa)\b", re.I)
Provider = Literal["codex", "openai", "gemini"]


class InspectInput(Input):
    repository_url: str = Field(min_length=1, max_length=MAX_URL)
    issue_url: str = Field(min_length=1, max_length=MAX_URL)
    baseline_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    ordinary_functional: bool


class RunInput(Input):
    run_id: str = Field(pattern=RUN_ID)


class PlanInput(RunInput):
    context_sha256: str = Field(pattern=SHA)
    provider: Provider
    consent: bool


class BaselineInput(RunInput):
    plan_sha256: str = Field(pattern=SHA)
    approve: bool


class NovaInput(RunInput):
    plan_sha256: str = Field(pattern=SHA)
    baseline_sha256: str = Field(pattern=SHA)
    provider: Provider
    consent: bool


@dataclass
class Case:
    context: dict
    files: dict
    deps: dict
    excerpts: list
    owner: str | None
    expires: float
    proposal: dict | None = None
    baseline: dict | None = None
    baseline_status: str | None = None
    nova_started: bool = False
    revised_control: bool = False


def _operator(request):
    return getattr(request.state, "operator", None)


def _journal(request):
    store = getattr(request.app.state, "receipts", None)
    if store is None:
        raise HTTPException(503, "No private reproduction journal is open.")
    path = Path(store.directory) / "repo-reproduction"
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("Unexpected journal directory")
    except OSError as exc:
        raise HTTPException(503, "The private reproduction journal is unavailable.") from exc
    return path


def _save(journal, record):
    ident = uuid4().hex
    raw = receipt_text(record | {"receipt_id": ident}).encode("utf-8")
    if len(raw) > MAX_RECEIPT:
        raise HTTPException(503, "The reproduction receipt exceeded its size limit.")
    path = journal / f"{ident}.json"
    try:
        # No reader can see a partially written receipt under the download name.
        staging = journal / f"{ident}.pending"
        with os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        staging.rename(path)
    except OSError as exc:
        raise HTTPException(503, "Could not save private reproduction evidence; no unrecorded verdict was returned.") from exc
    return {"receipt_id": ident, "receipt_sha256": sha256(raw).hexdigest()}


def _eligible(identity, raw):
    issue = issue_metadata(identity, raw)
    labels = raw.get("labels", [])
    if not isinstance(labels, list) or any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in labels):
        raise HTTPException(502, "GitHub returned invalid issue labels.")
    if (issue["state"] != "open" or not issue["description"].strip()
            or any(SECURITY_LABEL.search(row["name"].replace("_", " ")) for row in labels)
            or OUT_OF_SCOPE.search(issue["title"] + "\n" + (raw.get("body") or ""))):
        raise HTTPException(422, "Only an open, described, operator-reviewed ordinary functional issue is eligible.")
    return issue


def _configured(provider):
    if provider == "gemini":
        if self_host_model._gemini_config() is None:
            raise HTTPException(503, "Configure Gemini on this runner first.")
        return
    if not self_host_model.available()[provider]:
        detail = ("Configure a separate signed-in Codex CLI profile on the runner (PATCHTRIAL_CODEX_HOME)." if provider == "codex"
                  else "Configure PATCHTRIAL_OPENAI_MODEL and PATCHTRIAL_OPENAI_API_KEY on the runner first.")
        raise HTTPException(503, detail)


def _runner_failure(evidence):
    return next((row["reason"] for row in evidence["checks"] if row["status"] == "INFRASTRUCTURE_ERROR"), None)


def _can_revise_control(case):
    if case.revised_control or case.baseline_status != "HOLD" or case.baseline is None:
        return False
    checks = case.baseline["evidence"]["checks"]
    if len(checks) != 2:
        return False
    reported, control = checks
    return (reported["status"] == control["status"] == "ASSERTION_MISMATCH"
            and wire(reported["actual"]) == wire(case.proposal["plan"]["checks"][0]["reported"]))


def _receipt(case, status, reason, *, attempts=None, consent=None):
    return {"schema": SCHEMA, "status": status, "reason": reason, "recorded_at": utc_now(),
            "operator": case.owner, "context": case.context, "context_sha256": digest(case.context),
            **case.proposal, "baseline_approval": case.baseline["approval"], "baseline": case.baseline["evidence"],
            "baseline_sha256": digest(case.baseline), "nova_consent": consent, "attempts": attempts or []}


def reproduction_router(runtime: Runtime, *, github=None, runner=None, driver=None):
    """The network transport and replay hooks are replaceable only by in-process tests."""
    if github is None:
        github = GitHubSource()
    if github.mode != "anonymous":
        raise ValueError("Repository reproduction accepts only anonymous public GitHub reads.")
    if runner is None or driver is None:
        from . import repo_repro_runner

        runner = runner or repo_repro_runner.replay
        driver = driver or repo_repro_runner.driver_identity
    router = APIRouter(prefix=PREFIX)
    gate = asyncio.Lock()
    current: Case | None = None

    def case_for(request, run_id):
        if (current is None or current.context["run_id"] != run_id or current.owner != _operator(request)
                or current.expires <= monotonic()):
            raise HTTPException(409, "No matching current case. Inspect the pinned source again.")
        return current

    def proposal_for(case, sha):
        if (case.proposal is None or case.proposal["plan_sha256"] != sha
                or digest(case.proposal["plan"]) != sha):
            raise HTTPException(409, "Approve the exact current plan and checksum.")
        return case.proposal["plan"]

    async def run_checks(case, files, frozen, journal, *, original):
        try:
            if wire(await asyncio.to_thread(driver)) != wire(case.context["driver"]):
                return {"qualified": False, "checks": [], "synapse": None}, "The isolated runtime identity changed; inspect again."
            plan = loads_evidence_json(frozen)
            trace = await runner(files.copy(), case.deps.copy(), runtime.import_root, plan, journal)
            result = check_trace(loads_evidence_json(frozen), trace, baseline=original)
            wire(result)
            return result, _runner_failure(result)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, RecursionError):
            # Trusted worker errors are not evidence of the reported assertion.
            return {"qualified": False, "checks": [], "synapse": None}, "The sealed Python/Synapse check did not return valid evidence. Check the staged runtime and dependencies."

    @router.get("")
    async def info():
        return {"enabled": True, "providers": self_host_model.available() | {"gemini": self_host_model._gemini_config() is not None}, "kind": KIND, "max_nova_attempts": MAX_ATTEMPTS}

    @router.post("/inspect")
    async def inspect(request: Request):
        nonlocal current
        args = await read_input(request, InspectInput)
        if not args.ordinary_functional:
            raise HTTPException(422, "Confirm this is an ordinary functional report.")
        if gate.locked():
            raise HTTPException(409, "A reproduction step is already running.")
        async with gate:
            try:
                identity = parse_urls(args.repository_url, args.issue_url)
                if (identity.repository, identity.number, args.baseline_commit) != (runtime.repository, runtime.issue_number, runtime.commit):
                    raise ValueError("Stage this exact public repository, issue number and original commit in the runner first.")
                repository = await github.repository(identity.repository)
                if repository["private"]:
                    raise ValueError("This lane requires a public repository.")
                issue = _eligible(identity, await github._get(identity.repository, f"/issues/{identity.number}"))
                revision = await github.revision(identity.repository, "commit", runtime.commit)
                if revision != {"commit": runtime.commit, "tree": runtime.tree}:
                    raise ValueError("GitHub's original commit and tree do not match the staged pins.")
                files, deps = await asyncio.to_thread(runtime.load)
                excerpts = await asyncio.to_thread(context_files, files, runtime.editable_paths, issue)
            except PublicIssueError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            try:
                interpreter = loads_evidence_json(wire(await asyncio.to_thread(driver)))
            except (OSError, RuntimeError, ValueError) as exc:
                raise HTTPException(503, "Configure a working isolated macOS Seatbelt Python runtime on this runner.") from exc
            _journal(request)
            context = {"run_id": uuid4().hex, "repository": repository, "issue": issue,
                       "baseline_commit": runtime.commit, "tree": runtime.tree, "archive_sha256": runtime.archive_sha256,
                       "dependency_sha256": runtime.dependency_sha256, "import_root": runtime.import_root,
                       "driver": interpreter, "editable_paths": list(runtime.editable_paths),
                       "context_files": [{"path": part["path"], "kind": part["kind"], "sha256": part["sha256"],
                                          "excerpt_sha256": digest(part["text"])} for part in excerpts]}
            current = Case(context, files, deps, excerpts, _operator(request), monotonic() + TTL)
            return {"status": "CONTEXT_READY", "context_sha256": digest(context), **context}

    @router.post("/plan")
    async def plan(request: Request):
        args = await read_input(request, PlanInput)
        if not args.consent:
            raise HTTPException(422, "Approve sending the public context to the selected provider.")
        if gate.locked():
            raise HTTPException(409, "A reproduction step is already running.")
        async with gate:
            case = case_for(request, args.run_id)
            if args.context_sha256 != digest(case.context) or case.proposal is not None:
                raise HTTPException(409, "Use the fresh, exact staged context for one draft.")
            _configured(args.provider)
            try:
                proposal, provenance = await model_plan(args.provider, case.context["issue"], case.excerpts, case.files, runtime.import_root)
                proposal = validate_plan(proposal, case.files, runtime.import_root)
            except self_host_model.ModelUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            case.proposal = {"plan": proposal, "plan_sha256": digest(proposal), "provenance": provenance,
                             "plan_consent": {"provider": args.provider, "at": utc_now()}}
            return {"status": "PROPOSED", **case.proposal}

    @router.post("/baseline")
    async def baseline(request: Request):
        args = await read_input(request, BaselineInput)
        if not args.approve:
            raise HTTPException(422, "Approve the exact reviewed plan before replaying the original.")
        if gate.locked():
            raise HTTPException(409, "A reproduction step is already running.")
        async with gate:
            case = case_for(request, args.run_id)
            plan = proposal_for(case, args.plan_sha256)
            if case.baseline is not None:
                raise HTTPException(409, "The original approval has already been used.")
            journal = _journal(request)
            approval = {"run_id": args.run_id, "context_sha256": digest(case.context), "plan_sha256": args.plan_sha256,
                        "action": "approve-original-replay", "operator": case.owner, "at": utc_now()}
            case.baseline = {"approval": approval}
            observed, failure = await run_checks(case, case.files, wire(plan), journal, original=True)
            status = "REPRODUCED" if observed["qualified"] else "HOLD"
            reason = ("The original returned the exact reported wrong value; the healthy control passed." if observed["qualified"]
                      else failure or "The original did not match the reported failure with a passing healthy control.")
            case.baseline["evidence"] = observed
            receipt = _save(journal, _receipt(case, status, reason))
            case.baseline_status = status
            return {"status": status, "reason": reason, "baseline_sha256": digest(case.baseline),
                    "baseline": observed, "can_revise_control": _can_revise_control(case), **receipt}

    @router.post("/replan")
    async def replan(request: Request):
        args = await read_input(request, NovaInput)
        if not args.consent:
            raise HTTPException(422, "Approve sharing the observed control mismatch with the selected provider.")
        if gate.locked():
            raise HTTPException(409, "A reproduction step is already running.")
        async with gate:
            case = case_for(request, args.run_id)
            previous = proposal_for(case, args.plan_sha256)
            if not _can_revise_control(case) or digest(case.baseline) != args.baseline_sha256:
                raise HTTPException(409, "A control revision requires the matching reproduced bug and a failed healthy control.")
            _configured(args.provider)
            feedback = {"previous_plan": previous, "observed_checks": case.baseline["evidence"]["checks"]}
            try:
                proposal, provenance = await model_plan(
                    args.provider, case.context["issue"], case.excerpts, case.files, runtime.import_root,
                    control_feedback=feedback,
                )
                proposal = validate_plan(proposal, case.files, runtime.import_root)
            except self_host_model.ModelUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if (wire(proposal["operation"]) != wire(previous["operation"])
                    or wire(proposal["checks"][0]) != wire(previous["checks"][0])
                    or wire(proposal["checks"][1]["input"]) == wire(previous["checks"][1]["input"])):
                raise HTTPException(422, "Keep the reproduced case unchanged and choose a different healthy control.")
            case.proposal = {"plan": proposal, "plan_sha256": digest(proposal), "provenance": provenance,
                             "plan_consent": {"provider": args.provider, "at": utc_now()},
                             "control_revision": {"previous_plan_sha256": args.plan_sha256,
                                                  "previous_baseline_sha256": args.baseline_sha256}}
            case.baseline = None
            case.baseline_status = None
            case.revised_control = True
            return {"status": "PROPOSED", **case.proposal}

    @router.post("/nova")
    async def nova(request: Request):
        args = await read_input(request, NovaInput)
        if not args.consent:
            raise HTTPException(422, "Approve sending the frozen case to the selected Nova provider.")
        if gate.locked():
            raise HTTPException(409, "A reproduction step is already running.")
        async with gate:
            case = case_for(request, args.run_id)
            plan = proposal_for(case, args.plan_sha256)
            if case.baseline_status != "REPRODUCED" or digest(case.baseline) != args.baseline_sha256 or case.nova_started:
                raise HTTPException(409, "Nova needs the exact reproduced original and unused consent.")
            _configured(args.provider)
            journal = _journal(request)
            case.nova_started = True
            consent = {"provider": args.provider, "baseline_sha256": args.baseline_sha256, "at": utc_now(), "max_attempts": MAX_ATTEMPTS}
            frozen, original = wire(plan), case.baseline["evidence"]
            attempts, seen, previous = [], set(), None
            for _ in range(MAX_ATTEMPTS):
                attempt = {"status": "REJECTED", "replay": None}
                attempts.append(attempt)
                try:
                    raw, attempt["provenance"] = await model_patch(args.provider, case.context["issue"], case.files,
                            runtime.editable_paths, loads_evidence_json(frozen), original, previous)
                    delta, review = review_candidate(case.files, runtime.editable_paths, raw)
                    if review["semantic_sha256"] in seen:
                        raise ValueError("Nova repeated the same source change.")
                    seen.add(review["semantic_sha256"])
                    attempt.update(review)
                except self_host_model.ModelUnavailable as exc:
                    attempt.update(status="HOLD", reason=str(exc))
                    break
                except ValueError as exc:
                    attempt["reason"] = str(exc)
                    previous = {"status": attempt["status"], "reason": attempt["reason"]}
                    continue
                observed, failure = await run_checks(case, case.files | delta, frozen, journal, original=False)
                attempt["replay"] = observed
                if observed["qualified"]:
                    attempt.update(status="VERIFIED", reason="The frozen reported assertion and healthy control both passed.")
                    break
                attempt.update(status="HOLD", reason=failure or "At least one frozen assertion still did not pass.")
                if failure:
                    break
                previous = {"status": attempt["status"], "reason": attempt["reason"], "checks": observed["checks"],
                            "files": attempt["files"]}
            status = "VERIFIED" if attempts[-1]["status"] == "VERIFIED" else "HOLD"
            reason = attempts[-1]["reason"]
            receipt = _save(journal, _receipt(case, status, reason, attempts=attempts, consent=consent))
            return {"status": status, "reason": reason, "baseline": original, "attempts": attempts, **receipt}

    @router.get("/receipts/{receipt_id}")
    async def download(receipt_id: str, request: Request):
        if re.fullmatch(RUN_ID, receipt_id) is None:
            raise HTTPException(404, "No such local reproduction receipt.")
        try:
            path = _journal(request) / f"{receipt_id}.json"
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_RECEIPT or info.st_mode & 0o077:
                    raise ValueError
                raw = source.read(MAX_RECEIPT + 1)
            if len(raw) > MAX_RECEIPT:
                raise ValueError
            receipt = loads_evidence_json(raw)
            if receipt["receipt_id"] != receipt_id or receipt["operator"] != _operator(request) or receipt["schema"] != SCHEMA:
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise HTTPException(404, "No such local reproduction receipt.") from exc
        return Response(raw, media_type="application/json", headers={"Cache-Control": "no-store",
                       "Content-Disposition": f'attachment; filename="reproduction-{receipt_id}.json"',
                       "X-Receipt-SHA256": sha256(raw).hexdigest()})

    return router
