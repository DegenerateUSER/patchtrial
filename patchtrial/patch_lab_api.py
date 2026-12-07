"""Opt-in loopback API; a model never chooses the expectation or executes code."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import secrets
from subprocess import SubprocessError
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import nova_repair, prettytable_variants, rich_review, self_host_model
from .fixtures import digest
from .patch_lab import (CASE, EXPECTED, EXPECTATION_APPROVAL, PROTOCOL, assets, build_review,
                        create_seed, lock_record, nova_model_inputs, replay, replay_approval, verify_evidence)
from .patch_lab_handler import MAX_HANDLER, compile_handler
from .patch_lab_provider import apply_edit, model_provenance, request_text, strict_json
from .run_store import receipt_text, utc_now
from .sandbox import SampleSources

MAX_BODY = 32_768
RUN_ID = r"^[a-f0-9]{32}$"
SHA = r"^[a-f0-9]{64}$"
Source = Literal["developer", "model"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class LockInput(Input):
    proposal_sha256: str = Field(pattern=SHA)


class RunInput(Input):
    run_id: str = Field(pattern=RUN_ID)
    revision: int = Field(ge=0, le=100_000)


class SourceInput(RunInput):
    source: Source


class CandidateInput(RunInput):
    handler: str | None = Field(default=None, max_length=MAX_HANDLER)
    model_provider: Literal["codex", "openai"] | None = None
    consent: bool = False


class ReplayInput(RunInput):
    review_sha256: str = Field(pattern=SHA)


class RepairInput(LockInput):
    max_retries: int = Field(ge=0, le=nova_repair.MAX_RETRIES)
    consent: Literal[True]


class RichPlanInput(Input):
    issue_url: Literal["https://github.com/Textualize/rich/issues/4260"]
    consent: Literal[True]


class RichRunInput(RepairInput):
    plan_id: str = Field(pattern=RUN_ID)


class VariantInput(LockInput):
    source: Literal["nova", "developer"]
    branch: str | None = Field(default=None, max_length=95)
    max_retries: int = Field(default=0, ge=0, le=nova_repair.MAX_RETRIES)
    consent: bool = False
    plan_id: str | None = Field(default=None, pattern=RUN_ID)


class VariantPlanInput(Input):
    method: Literal["provided", "codex"]
    before: list[str] = Field(default_factory=list, max_length=6)
    after: list[str] = Field(default_factory=list, max_length=6)
    issue: str | None = Field(default=None, max_length=4800)
    consent: bool = False


async def read_input(request, schema):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Send a JSON Patch Lab request.")
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BODY:
                    raise HTTPException(413, "The Patch Lab request is too large.")
                data.extend(chunk)
        return schema.model_validate(strict_json(data))
    except (ValidationError, ValueError, RecursionError, TimeoutError) as exc:
        raise HTTPException(422, "The Patch Lab request does not match this step's input.") from exc


@dataclass
class LabRun:
    record: dict
    seed: bytes
    baseline: dict
    source: Source = "developer"
    revision: int = 0
    review: dict | None = None
    exchange: dict | None = None

    def invalidate(self):
        self.revision += 1
        self.review = self.exchange = None


def patch_lab_router(provider):
    source, server = assets()
    router = APIRouter(prefix="/api/patch-lab")
    gate = asyncio.Lock()
    active: LabRun | None = None
    reviewed_variant: tuple[str, str, dict, dict] | None = None

    def current(body) -> LabRun:
        if active is None or active.record["run_id"] != body.run_id or active.revision != body.revision:
            raise HTTPException(409, "This Patch Lab step is stale. Lock Nova again or use the current revision.")
        return active

    def journal(request):
        store = getattr(request.app.state, "receipts", None)
        if store is None:
            raise HTTPException(503, "The private local Patch Lab journal is unavailable.")
        path = Path(store.directory) / "nova-patch-lab"
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
            raise HTTPException(503, "The private local Patch Lab journal is unavailable.")
        return path

    def save(path, name, item):
        raw = receipt_text(item).encode("utf-8")
        try:
            with (path / name).open("xb") as f:
                f.write(raw)
        except OSError as exc:
            raise HTTPException(503, "Could not save the private Patch Lab evidence.") from exc
        return sha256(raw).hexdigest()

    def rich_runtime(request):
        config = rich_review.Runtime.configured(journal(request))
        if config is None:
            raise HTTPException(404, "This runner has no enrolled Rich repository.")
        return config

    def rich_model():
        if not self_host_model.available()["codex"]:
            raise HTTPException(503, "Connect Codex on this runner to use Nova.")
        model = os.environ.get("PATCHTRIAL_NOVA_CODEX_MODEL")
        if model and not self_host_model.MODEL.fullmatch(model):
            raise HTTPException(503, "The configured Nova model name is invalid.")
        return model

    def rich_record(request, record_id, kind):
        if len(record_id) != 32 or any(char not in "0123456789abcdef" for char in record_id):
            raise HTTPException(404, "No such Rich review record.")
        path = journal(request) / f"{record_id}-rich-{kind}.json"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such Rich review record.")
        return path.read_bytes()

    def rich_plan_view(plan, plan_id, checksum):
        return {"plan_id": plan_id, "proposal_sha256": checksum, "cases": plan["lock"]["cases"],
                "baseline": plan["baseline"], "base_commit": plan["lock"]["baseline_commit"]}

    @router.get("/rich/plans/{plan_id}")
    async def open_rich_plan(plan_id: str, request: Request):
        rich_runtime(request)
        raw = rich_record(request, plan_id, "plan")
        return rich_plan_view(strict_json(raw), plan_id, sha256(raw).hexdigest())

    @router.get("/rich")
    async def rich_info():
        if rich_review.Runtime.configured() is None:
            raise HTTPException(404, "This runner has no enrolled Rich repository.")
        return {"issue_url": rich_review.ISSUE_URL, "max_retries": nova_repair.MAX_RETRIES,
                "codex_available": self_host_model.available()["codex"]}

    @router.post("/rich/plan")
    async def rich_plan(request: Request):
        await read_input(request, RichPlanInput)
        config = rich_runtime(request)
        model = rich_model()
        if gate.locked():
            raise HTTPException(409, "Patch Lab is already running a trial.")
        async with gate:
            try:
                plan = await rich_review.prepare(config, model)
            except self_host_model.ModelUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, "The pinned Rich reproduction could not be verified.") from exc
            except (RuntimeError, OSError, TimeoutError, SubprocessError) as exc:
                raise HTTPException(503, "The original Rich build could not complete its replay.") from exc
            plan_id = secrets.token_hex(16)
            checksum = save(config.scratch, f"{plan_id}-rich-plan.json", plan)
            return rich_plan_view(plan, plan_id, checksum)

    @router.post("/rich")
    async def rich_run(request: Request):
        args = await read_input(request, RichRunInput)
        config = rich_runtime(request)
        model = rich_model()
        raw = rich_record(request, args.plan_id, "plan")
        if sha256(raw).hexdigest() != args.proposal_sha256:
            raise HTTPException(409, "The test plan changed. Verify the reproduction again.")
        if gate.locked():
            raise HTTPException(409, "Patch Lab is already running a trial.")
        async with gate:
            try:
                result = await rich_review.repair(config, strict_json(raw), args.max_retries, model)
            except ValueError as exc:
                raise HTTPException(409, "Verify the reproduction again against the enrolled Rich build.") from exc
            except (RuntimeError, OSError, TimeoutError, SubprocessError) as exc:
                raise HTTPException(503, "The Rich candidate could not complete its replay.") from exc
            receipt_id = secrets.token_hex(16)
            result.update(receipt_id=receipt_id, plan_id=args.plan_id, plan_record_sha256=args.proposal_sha256,
                          recorded_at=utc_now())
            checksum = save(config.scratch, f"{receipt_id}-rich-receipt.json", result)
            return {"receipt": result, "receipt_sha256": checksum}

    @router.get("/rich/receipts/{receipt_id}")
    async def download_rich_receipt(receipt_id: str, request: Request):
        raw = rich_record(request, receipt_id, "receipt")
        return Response(raw, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="rich-4260-{receipt_id}.json"',
                                 "X-Receipt-Sha256": sha256(raw).hexdigest(), "Cache-Control": "no-store"})

    @router.get("/variants")
    async def variant_info():
        if prettytable_variants.Runtime.configured(None) is None:
            raise HTTPException(404, "This runner has no enrolled PrettyTable fixture.")
        plan = prettytable_variants.PLAN
        return {"proposal_sha256": prettytable_variants.LOCK_SHA, "scenarios": sum(map(len, plan.values())),
                "checks": sum(len(entry) for group in plan.values() for entry in group.values()),
                "groups": len(plan), "max_retries": nova_repair.MAX_RETRIES,
                "codex_available": self_host_model.available()["codex"]}

    @router.post("/variants/plan")
    async def variant_plan(request: Request):
        nonlocal reviewed_variant
        args = await read_input(request, VariantPlanInput)
        config = prettytable_variants.Runtime.configured(journal(request))
        if config is None:
            raise HTTPException(404, "This runner has no enrolled PrettyTable fixture.")
        if args.method == "provided" and (args.issue is not None or args.consent):
            raise HTTPException(422, "Send the before and after column names for the supplied reproduction.")
        if args.method == "codex" and (not args.issue or not args.issue.strip() or not args.consent or args.before or args.after):
            raise HTTPException(422, "Paste the report and approve sending it to Codex.")
        if gate.locked():
            raise HTTPException(409, "Patch Lab is already running a trial.")
        async with gate:
            reviewed_variant = None
            try:
                if args.method == "provided":
                    plan = prettytable_variants.prepare_reproduction(args.before, args.after, "provided")
                    rationale = "Uses the supplied rename and variants derived from its column names."
                else:
                    plan, rationale = await prettytable_variants.propose_reproduction(config, args.issue)
                    if plan is None:
                        return {"status": "NEEDS_INPUT", "reason": rationale}
                baseline = await prettytable_variants.verify_plan(config, plan)
            except self_host_model.ModelUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            except ValueError as exc:
                return {"status": "NEEDS_INPUT", "reason": str(exc)}
            except (RuntimeError, OSError, TimeoutError) as exc:
                raise HTTPException(503, "The reviewed baseline replay could not verify this plan.") from exc
            plan_id = secrets.token_hex(16)
            evidence = {"plan_id": plan_id, "plan": plan, "baseline": baseline, "rationale": rationale}
            checksum = save(config.scratch, f"{plan_id}-variant-plan.json", evidence)
            reviewed_variant = (plan_id, checksum, plan, baseline)
            return {"status": "READY", "plan_id": plan_id, "proposal_sha256": checksum,
                    "rationale": rationale, "origin": plan["origin"], "inputs": plan["inputs"],
                    "expected": plan["expected"]["additional"],
                    "scenarios": sum(map(len, plan["expected"].values())), "checks": baseline["checks"],
                    "failures": [check for check in baseline["failed"] if check["case"] == "supplied-reproduction"]}

    @router.post("/variants")
    async def variant_run(request: Request):
        args = await read_input(request, VariantInput)
        config = prettytable_variants.Runtime.configured(journal(request))
        if config is None:
            raise HTTPException(404, "This runner has no enrolled PrettyTable fixture.")
        if args.source == "developer" and (not args.branch or args.consent or args.max_retries):
            raise HTTPException(422, "Provide the developer branch from the enrolled repository.")
        if args.source == "nova" and (args.branch is not None or not args.consent):
            raise HTTPException(422, "Approve sending the reviewed baseline to Codex.")
        if args.source == "nova" and not self_host_model.available()["codex"]:
            raise HTTPException(503, "Connect Codex to run Nova, or supply a developer branch.")
        model = os.environ.get("PATCHTRIAL_NOVA_CODEX_MODEL")
        if args.source == "nova" and model and not self_host_model.MODEL.fullmatch(model):
            raise HTTPException(503, "The configured Nova model name is invalid.")
        if gate.locked():
            raise HTTPException(409, "Patch Lab is already running a trial.")
        async with gate:
            plan, observed = prettytable_variants.LOCK, None
            if args.plan_id is not None:
                if reviewed_variant is None or (args.plan_id, args.proposal_sha256) != reviewed_variant[:2]:
                    raise HTTPException(409, "Review the current reproduced test plan before running it.")
                _, _, plan, observed = reviewed_variant
            elif args.proposal_sha256 != prettytable_variants.LOCK_SHA:
                raise HTTPException(409, "Reload the locked test plan before running a variant review.")
            try:
                result = await prettytable_variants.run(config, args.branch, args.max_retries, model=model,
                                                         plan=plan, baseline=observed)
            except (ValueError, SyntaxError) as exc:
                raise HTTPException(422, str(exc)) from exc
            except (RuntimeError, OSError, TimeoutError) as exc:
                raise HTTPException(503, "The reviewed PrettyTable runner could not complete the replay.") from exc
            receipt_id = secrets.token_hex(16)
            result.update(receipt_id=receipt_id, recorded_at=utc_now())
            checksum = save(config.scratch, f"{receipt_id}-variants.json", result)
            return {"receipt": result, "receipt_sha256": checksum}

    @router.get("/variants/receipts/{receipt_id}")
    async def download_variants(receipt_id: str, request: Request):
        if len(receipt_id) != 32 or any(c not in "0123456789abcdef" for c in receipt_id):
            raise HTTPException(404, "No such variant receipt.")
        path = journal(request) / f"{receipt_id}-variants.json"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such variant receipt.")
        return Response(path.read_bytes(), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="prettytable-{receipt_id}.json"'})

    @router.get("/repair")
    async def repair_info():
        plan = nova_repair.test_plan()
        return {"title": nova_repair.TITLE, "proposal_sha256": digest(plan), "checks": plan["checks"],
                "max_retries": nova_repair.MAX_RETRIES, "codex_available": self_host_model.available()["codex"]}

    @router.post("/repair")
    async def repair(request: Request):
        args = await read_input(request, RepairInput)
        if args.proposal_sha256 != digest(nova_repair.test_plan()):
            raise HTTPException(409, "Reload Patch Lab to review the current test.")
        if not self_host_model.available()["codex"]:
            raise HTTPException(503, "The runner needs a Codex connection for this test.")
        model = os.environ.get("PATCHTRIAL_NOVA_CODEX_MODEL")
        if model and not self_host_model.MODEL.fullmatch(model):
            raise HTTPException(503, "The configured Nova model name is invalid.")
        if gate.locked():
            raise HTTPException(409, "Patch Lab is already running a trial.")
        async with gate:
            path = journal(request)
            try:
                files = nova_repair.baseline_files()
            except (OSError, ValueError) as exc:
                raise HTTPException(503, "The reviewed Nova fixture is unavailable.") from exc
            receipt = await nova_repair.run_repair(files, args.max_retries, model=model)
            receipt_id = secrets.token_hex(16)
            receipt.update(receipt_id=receipt_id, recorded_at=utc_now())
            checksum = save(path, f"{receipt_id}-repair.json", receipt)
            return {"receipt": receipt, "receipt_sha256": checksum}

    @router.get("/repair/receipts/{receipt_id}")
    async def download_repair(receipt_id: str, request: Request):
        if len(receipt_id) != 32 or any(c not in "abcdef0123456789" for c in receipt_id):
            raise HTTPException(404, "No such Nova repair receipt.")
        path = journal(request) / f"{receipt_id}-repair.json"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such Nova repair receipt.")
        return Response(path.read_bytes(), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="nova-repair-{receipt_id}.json"'})

    @router.get("")
    async def info():
        return {"enabled": True, "model": None if provider is None else provider.model,
                "hosted_models": self_host_model.available(),
                "expected": EXPECTED, "proposal_sha256": CASE.digest, "baseline_handler": source.activation.decode()}

    @router.post("/lock")
    async def lock(request: Request):
        nonlocal active
        args = await read_input(request, LockInput)
        if args.proposal_sha256 != CASE.digest:
            raise HTTPException(409, "Review the current Nova expectation before locking it.")
        async with gate:
            active = None
            run_id = secrets.token_hex(16)
            seed = create_seed()
            record = lock_record(run_id, utc_now(), sha256(seed).hexdigest())
            path = journal(request)
            save(path, f"{run_id}-lock.json", record)  # Written before any generation is possible.
            try:
                baseline = await replay("original", seed, source, server)
            except Exception as exc:
                raise HTTPException(503, "Local baseline replay did not complete. No candidate was authorized.") from exc
            save(path, f"{run_id}-baseline.json", baseline)
            if baseline["verdict"] != "REPRODUCED":
                raise HTTPException(409, "The Nova baseline was not reproduced with a healthy control. No candidate was authorized.")
            active = LabRun(record, seed, baseline)
            return {"run_id": run_id, "source": active.source, "revision": active.revision,
                    "expectation_approval_sha256": EXPECTATION_APPROVAL, "baseline": baseline}

    @router.post("/source")
    async def select_source(request: Request):
        args = await read_input(request, SourceInput)
        async with gate:
            run = current(args)
            run.invalidate()
            run.source = args.source
            return {"source": run.source, "revision": run.revision}

    @router.post("/candidate")
    async def candidate(request: Request):
        args = await read_input(request, CandidateInput)
        async with gate:
            run = current(args)
            run.invalidate()
            exchange = None
            try:
                if run.source == "developer":
                    if args.handler is None or args.model_provider is not None or args.consent:
                        raise ValueError("Paste one supported developer handler. No model was called.")
                    handler = args.handler
                else:
                    if args.handler is not None:
                        raise ValueError("A model request cannot include a developer handler.")
                    if args.model_provider is not None:
                        if not args.consent:
                            raise ValueError('Approve sharing the reviewed workspace context with this provider before generating.')
                        instruction, choices = nova_model_inputs(source.activation, run.record, run.baseline)
                        generated = await self_host_model.choose(args.model_provider, instruction, choices)
                        exchange = {'provider': args.model_provider, 'response': generated['response']}
                        edit = generated['choice']
                    else:
                        if provider is None:
                            raise ValueError("Local generation is not configured. No fallback was used.")
                        payload = request_text(provider.model, source.activation, run.record["expected"], run.baseline)
                        response = await asyncio.to_thread(provider.complete, payload)
                        exchange = {"port": provider.port, "model": provider.model, "request": payload, "response": response}
                        edit, _ = model_provenance(provider.port, provider.model, source.activation, payload, response)
                    save(journal(request), f"{args.run_id}-{run.revision}-exchange.json", exchange)
                    handler = compile_handler(apply_edit(source.activation, edit), source.activation).decode()
                review = build_review(run.record, run.baseline, run.revision, source, handler, exchange)
            except ValueError as exc:
                return {"revision": run.revision, "status": "HOLD", "reason": str(exc)}
            save(journal(request), f"{args.run_id}-{run.revision}-review.json", review)
            run.review, run.exchange = review, exchange
            return {"revision": run.revision, "review": review}

    @router.post("/replay")
    async def verify(request: Request):
        args = await read_input(request, ReplayInput)
        async with gate:
            run = current(args)
            review, exchange = run.review, run.exchange
            if review is None or review["review_sha256"] != args.review_sha256:
                raise HTTPException(409, "Approve the exact current handler diff before replay.")
            run.invalidate()  # Review approval is single-use, including after failure.
            shell = SampleSources(source.app, review["handler"].encode("utf-8"))
            result = None
            reason = None
            try:
                result = await replay("candidate", run.seed, shell, server)
            except Exception:
                reason = "Local Synapse replay did not complete. This candidate is not verified."
            status = "HOLD" if result is None else {"PASSED": "VERIFIED", "REJECTED": "REJECTED", "HOLD": "HOLD"}[result["verdict"]]
            receipt_id = secrets.token_hex(16)
            receipt = {"schema": PROTOCOL, "receipt_id": receipt_id, "run_id": args.run_id,
                "case_id": CASE.case.id, "revision": args.revision, "lock": run.record, "baseline": run.baseline,
                "expectation_approval_sha256": EXPECTATION_APPROVAL, "approval_sha256": replay_approval(run.record, review),
                "review": review, "exchange": exchange, "candidate": result, "status": status, "reason": reason}
            try:
                verify_evidence(receipt)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise HTTPException(500, "Replay evidence did not match its reviewed inputs. No verdict was published.") from exc
            checksum = save(journal(request), f"{receipt_id}.json", receipt)
            return {"revision": run.revision, "receipt_id": receipt_id, "receipt_sha256": checksum, "receipt": receipt}

    @router.get("/receipts/{receipt_id}")
    async def download(receipt_id: str, request: Request):
        if len(receipt_id) != 32 or any(c not in "abcdef0123456789" for c in receipt_id):
            raise HTTPException(404, "No such local Patch Lab receipt.")
        path = journal(request) / f"{receipt_id}.json"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "No such local Patch Lab receipt.")
        return Response(path.read_bytes(), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="nova-patch-{receipt_id}.json"'})

    return router
