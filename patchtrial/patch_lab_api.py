"""Opt-in loopback API; a model never chooses the expectation or executes code."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import secrets
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .patch_lab import (CASE, EXPECTED, EXPECTATION_APPROVAL, PROTOCOL, assets, build_review,
                        create_seed, lock_record, nova_model_inputs, replay, replay_approval, verify_evidence)
from .patch_lab_handler import MAX_HANDLER, compile_handler
from .patch_lab_provider import apply_edit, model_provenance, request_text, strict_json
from .run_store import receipt_text, utc_now
from .sandbox import SampleSources
from . import self_host_model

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
