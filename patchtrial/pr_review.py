"""Common reviewed-PR runner for the CLI and authenticated console."""
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import pr_datasette, pr_heldout
from .pr_synapse import (CatalogChanged, CatalogError, DiscoveryUnavailable, LINUX_VENDOR_BUNDLE_SHA,
                         HELDOUT_A, HELDOUT_B, REVISION_B, ReviewedSynapse, SURFACES, TOOLS, _wire, require_catalog)
from .pr_vendor_pin import TREE_SHA256
from .synapse_capture import AppResponse
from .team_config import KANBOARD_CASE_ID


RUN_SCHEMA = "patchtrial-synapse-pr-run/v1"
SCOPE = "reviewed-pr-local-macos-seatbelt"
LINUX_RUN_SCHEMA = "patchtrial-synapse-pr-run/v2"
LINUX_SCOPE = "reviewed-pr-linux-arm64-rootless-podman"
LINUX_KIND = "linux-arm64-rootless-podman"
LINUX_IMAGE = "sha256:9248f36f538896fdeb2f2ef68595b9a98439737e6d6f526f902ea1c8fe582d49"
ACTIVE_CASES = frozenset({pr_datasette.CASE, KANBOARD_CASE_ID})
CLI_CASES = ACTIVE_CASES | {pr_heldout.CASE}


def review_digest(review):
    return sha256(_wire(review)).hexdigest()


def _app_payload(captures):
    return {"observations_sha256": review_digest(captures), "app_dispatch_count": len(captures)}


def _adapter(case):
    if case == KANBOARD_CASE_ID:
        from . import pr_kanboard
        return pr_kanboard
    return pr_datasette


def pinned_review(case, candidate, *, linux=False):
    if case == pr_heldout.CASE:
        if linux:
            raise ValueError("The held-out footer replay requires the reviewed macOS runtime")
        return pr_heldout.review_description(candidate)
    if case not in ACTIVE_CASES:
        raise ValueError("Choose a reviewed PR case")
    review = _adapter(case).review_description(candidate)
    if linux:
        review["worker"] |= {"kind": LINUX_KIND, "image_id": LINUX_IMAGE,
                             "vendor_bundle_sha256": LINUX_VENDOR_BUNDLE_SHA,
                             "vendor_tree_sha256": TREE_SHA256}
    return review


def receipt_format(review):
    return (LINUX_RUN_SCHEMA, LINUX_SCOPE) if review["worker"]["kind"] == LINUX_KIND else (RUN_SCHEMA, SCOPE)


def _catalog_pins_match(case, catalog, *, linux):
    if case == pr_heldout.CASE:
        surfaces = () if linux else (HELDOUT_A, HELDOUT_B)
    else:
        surfaces = (SURFACES[case], REVISION_B[case]) if linux else (SURFACES[case],)
    return type(catalog) is dict and any((case, s.contract_sha256, s.generated_sha256) ==
        (catalog.get("case_id"), catalog.get("contract_sha256"), catalog.get("generated_sha256")) for s in surfaces)


def _app_response(case, captures):
    if case == pr_heldout.CASE:
        method, path = "GET", "/"
    else:
        method, path = ("POST", "/fixture/move-task") if case == KANBOARD_CASE_ID else ("GET", "/fixture/widgets")
    return AppResponse(method, path, 200, _app_payload(captures))


def _recompute(review, evidence):
    case = review["case_id"]
    if case not in CLI_CASES or type(evidence) is not dict or evidence.keys() != {
        "live_catalog", "call", "captures", "dispatch_count",
    }:
        raise ValueError("Unknown replay evidence shape")
    approved = review["discovery"]
    require_catalog(approved, approved)
    live, call, captures, count = (evidence[key] for key in ("live_catalog", "call", "captures", "dispatch_count"))
    linux = receipt_format(review)[0] == LINUX_RUN_SCHEMA
    if (linux or case == pr_heldout.CASE) and live is not None and not _catalog_pins_match(case, live, linux=linux):
        raise ValueError("Live discovery does not match a reviewed revision")
    if type(count) is not int or type(captures) is not list:
        raise ValueError("Invalid dispatch summary")
    checks = {"approved_catalog_matches": False, "generated_tool_called": False}
    if call is None and captures == [] and count == 0:
        if live is None:
            reason = "SYNAPSE_DISCOVERY_UNAVAILABLE"
        else:
            try:
                require_catalog(approved, live)
            except CatalogChanged:
                reason = "STALE_SYNAPSE_CATALOG"
            else:
                raise ValueError("A matching live catalog was not executed")
        return {"status": "HOLD", "reason": reason, "checks": checks, "evidence": evidence}
    require_catalog(approved, live)
    surface = HELDOUT_A if case == pr_heldout.CASE else SURFACES[case]
    if (count != 2 or type(call) is not dict or call.keys() != {
        "tool", "arguments", "bridge_http", "app", "catalog_sha256", "duration_ms",
    } or call["tool"] != TOOLS[case] or _wire(call["arguments"]) != _wire(dict(surface.arguments))
            or type(call["bridge_http"]) is not int or call["bridge_http"] != 200
            or call["catalog_sha256"] != approved["catalog_sha256"]
            or type(call["duration_ms"]) is not int or call["duration_ms"] < 0
            or _wire(call["app"]) != _wire(asdict(_app_response(case, captures)))):
        raise ValueError("The actual generated tool did not bind both app observations")
    if case == pr_heldout.CASE:
        verdict, comparison = pr_heldout.compare_captures(review["candidate"], captures)
    elif linux:
        verdict, comparison = _adapter(case).compare_captures(review["candidate"], captures, linux=True)
    else:
        verdict, comparison = _adapter(case).compare_captures(review["candidate"], captures)
    checks.update(approved_catalog_matches=True, generated_tool_called=True)
    return {"status": "VERIFIED" if verdict["verdict"] == "VERIFIED" else "HOLD",
            "reason": verdict["reason"], "checks": checks | verdict["checks"],
            "comparison": comparison, "evidence": evidence}


def validate_review(review):
    if type(review) is not dict or type(review.get("case_id")) is not str or review["case_id"] not in CLI_CASES:
        raise ValueError("Choose a reviewed PR case")
    case = review["case_id"]
    approved = review.get("discovery")
    if not isinstance(approved, dict):
        raise CatalogError("Missing approved Synapse catalog")
    require_catalog(approved, approved)
    claimed_worker = review.get("worker")
    linux = isinstance(claimed_worker, dict) and claimed_worker.get("kind") == LINUX_KIND
    if (not _catalog_pins_match(case, approved, linux=linux) or
            _wire(review) != _wire(pinned_review(case, review.get("candidate"), linux=linux) | {"discovery": approved})):
        raise ValueError("Review does not match the built-in PR and fixture pins")


class PRReviewRunner:
    def __init__(self, *, cli: Path | None, inputs: Path, scratch: Path, worker=None, vendor=None, selector=None,
                 heldout_selector=None):
        if worker is not None and worker.image_id != LINUX_IMAGE:
            raise ValueError("Linux replay must use the reviewed local image digest")
        self.inputs = inputs
        self.scratch = scratch
        self.worker = worker
        self.synapse = ReviewedSynapse(cli, scratch, worker=worker, vendor=vendor, selector=selector,
                                      heldout_selector=heldout_selector)

    def status(self, case):
        reason = self.synapse.readiness_reason(case)
        if reason is None and case == KANBOARD_CASE_ID and self.worker is None:
            from .pr_kanboard import readiness_reason
            reason = readiness_reason()
        if reason is None and not all((self.inputs / case / f"source-{role}.tar").is_file()
                                      for role in ("base", "fix", "noop")):
            reason = "REVIEWED_APP_INPUTS_NOT_STAGED"
        return {"status": "UNAVAILABLE", "reason": reason} if reason else {"status": "READY", "reason": "LOCAL_REVIEW_RUNTIME"}

    async def review(self, case, candidate):
        if case not in CLI_CASES:
            raise ValueError("Choose a reviewed PR case")
        description = pinned_review(case, candidate, linux=self.worker is not None)
        return {**description, "discovery": await self.synapse.review(case)}

    async def run(self, review, approved_sha256, *, stop=None):
        validate_review(review)
        linux = receipt_format(review)[0] == LINUX_RUN_SCHEMA
        if linux != (self.worker is not None):
            raise ValueError("Approval binds a different replay runtime")
        if review_digest(review) != approved_sha256:
            raise ValueError("Approval does not match the complete reviewed PR")
        case, candidate, approved = (review[key] for key in ("case_id", "candidate", "discovery"))
        calls, captures = [], []
        live = None
        with TemporaryDirectory(prefix="pr-app-", dir=self.scratch) as name:
            runtime = Path(name).resolve()

            def observe():
                if case == pr_heldout.CASE:
                    captures.extend(pr_heldout.capture_pair(self.inputs, runtime, candidate, stop=stop))
                elif case == KANBOARD_CASE_ID:
                    from .pr_kanboard import capture_pair
                    options = {"worker": self.worker} if linux else {}
                    captures.extend(capture_pair(self.inputs, runtime, candidate, stop=stop, **options))
                else:
                    captures.extend(pr_datasette.capture_pair(self.inputs, runtime, candidate, stop=stop, worker=self.worker))
                return _app_response(case, captures)

            try:
                calls.append(await self.synapse.invoke(case, approved, observe))
                live = approved
            except CatalogChanged as exc:
                live = exc.live
            except DiscoveryUnavailable:
                if captures:
                    raise
        return _recompute(review, {"live_catalog": live, "call": calls[0] if calls else None,
                                   "captures": captures, "dispatch_count": len(captures)})
