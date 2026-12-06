"""Recompute a supported saved receipt, not an attestation of its origin."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import stat

from .benchmark_verdict import loads_evidence_json
from .fixtures import digest
from .operators import operator_name
from .pr_issue_enrollment import SOURCE_KIND as SNAPSHOT_KIND, datasette_snapshot_source
from .pr_review import CLI_CASES, LINUX_RUN_SCHEMA, RUN_SCHEMA as PR_SCHEMA, _recompute, receipt_format, review_digest, validate_review
from .pr_synapse import HELDOUT_CASE
from .team_config import CASE_ID, KANBOARD_CASE_ID, REPOSITORY
from .team_worker import WorkerError, review_case, verify_job

MAX_RECEIPT_BYTES = 1024 * 1024
SCHEMA = "patchtrial-team-run/v1"
SCOPE = "team-curated-functional"
EVIDENCE_SCHEMA = "patchtrial-team-verification-evidence/v1"
HEX_32 = re.compile(r"[0-9a-f]{32}")
HEX_64 = re.compile(r"[0-9a-f]{64}")
PIN = re.compile(r"sha256:[0-9a-f]{64}")
TEAM_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
PUBLIC_CASES = {
    CASE_ID: ("Datasette #1681: Decimal filters", "simonw/datasette", 1681),
    KANBOARD_CASE_ID: ("Kanboard #5376: Saved estimate", "kanboard/kanboard", 5376),
}
RECEIPT_KEYS = {"schema", "scope", "run_id", "case", "source", "review", "approval", "status", "started_at",
                "finished_at", "result", "reason"}
SOURCE_KEYS = {"kind", "team_id", "repository", "repository_id", "number", "github_id", "title", "state",
               "url", "updated_at", "fetched_at"}
FIXTURE_KEYS = {"capture_sha256", "note", "worker_pin_kind"}
APPROVAL_KEYS = {"kind", "approval_id", "operator", "proposal_id", "proposal_sha256", "approved_at", "approval_sha256"}
LIMITATION = ("Not a new execution or an attestation of the runner, source, or reviewer. "
              "The check compares saved observations with pinned local fixtures and recomputes the receipt's internal hashes.")


class ReceiptCheckError(ValueError):
    """Static user-facing rejection; never includes data from the input."""


@dataclass(frozen=True, slots=True)
class CheckedReceipt:
    run_id: str  # Local journal routing only; never format this into PR text.
    case_id: str
    verdict: str
    checks: dict[str, bool]
    receipt_sha256: str
    evidence_scope: str
    markdown: str

    def report(self):
        return {"schema": "patchtrial-offline-receipt-check/v1", "receipt_sha256": self.receipt_sha256,
                "case_id": self.case_id, "verdict": self.verdict, "checks": self.checks,
                "evidence_scope": self.evidence_scope, "limitation": LIMITATION}


def _require(condition, message):
    if not condition:
        raise ReceiptCheckError(message)


def _object(value: object, keys: set[str] | None = None) -> dict:
    if type(value) is not dict or (keys is not None and value.keys() != keys):
        raise ReceiptCheckError("Malformed receipt structure")
    return value


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _text(value, max_chars):
    if type(value) is not str or not value or len(value) > max_chars:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _time(value):
    if not _text(value, 40) or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _parse(raw):
    try:
        return _object(loads_evidence_json(raw), RECEIPT_KEYS)
    except (ValueError, RecursionError):
        raise ReceiptCheckError("Malformed receipt JSON or structure") from None


def _source_kind(value, image_id):
    source = _object(value)
    kind = source.get("kind")
    fixture = kind == "local-retained-capture-fixture"
    _require(fixture or kind == "github-issue", "Unsupported receipt source")
    _object(source, SOURCE_KEYS | FIXTURE_KEYS if fixture else SOURCE_KEYS)
    repo = source["repository"]
    _require(_matches(source["team_id"], TEAM_ID) and _matches(repo, REPOSITORY) and repo.partition("/")[2] not in {".", ".."}
             and all(type(source[k]) is int and 1 <= source[k] <= 2**63 - 1 for k in ("repository_id", "github_id", "number"))
             and _text(source["title"], 512) and source["state"] in ("open", "closed")
             and _time(source["updated_at"]) and _time(source["fetched_at"]), "Malformed receipt source")
    if fixture:
        _require(_matches(source["capture_sha256"], HEX_64) and image_id == "sha256:" + source["capture_sha256"]
                 and source["worker_pin_kind"] == "sha256-of-retained-capture-not-container-image"
                 and _text(source["note"], 1024) and _text(source["url"], 1024), "Invalid retained-capture binding")
        return "Retained-capture fixture"
    _require(source["url"] == f"https://github.com/{repo}/issues/{source['number']}", "Malformed receipt source URL")
    return "Saved team receipt"


def _check_approval(receipt, *, local_cli=False):
    approval = _object(receipt["approval"], APPROVAL_KEYS)
    _require(approval["kind"] == ("local-cli" if local_cli else "team-operator") and operator_name(approval["operator"])
             and all(_matches(approval[k], HEX_32) for k in ("approval_id", "proposal_id"))
             and all(_matches(approval[k], HEX_64) for k in ("approval_sha256", "proposal_sha256"))
             and _time(approval["approved_at"]), "Malformed receipt approval")
    actual = digest({key: value for key, value in approval.items() if key != "approval_sha256"})
    _require(compare_digest(actual, approval["approval_sha256"]), "Approval digest does not match")
    proposal = review_digest(receipt["review"]) if local_cli else digest({"schema": "patchtrial-team-proposal/v1",
        "proposal_id": approval["proposal_id"], "operator": approval["operator"],
        "source": receipt["source"], "review": receipt["review"]})
    _require(compare_digest(proposal, approval["proposal_sha256"]), "Proposal digest does not match")


def _observations(case, evidence):
    if case == KANBOARD_CASE_ID:
        observed = evidence["kanboard"]
        return (("Saved estimate", *(f"{observed[role]['estimate_hours']} h" for role in ("baseline", "reference"))),
                ("Task moved", *("Yes" if observed[role]["task_moved"] else "No" for role in ("baseline", "reference"))),
                ("Automatic timer started", *("Yes" if observed[role]["timer_started"] else "No" for role in ("baseline", "reference"))))
    builds = evidence["comparison"]["builds"]
    return tuple((label, *(", ".join(map(str, builds[role][group][key])) or "No rows" for role in ("baseline", "reference")))
                 for label, group, key in (("Greater than 2", "control", "above_two"), ("Greater than 3.5", "outcome", "above_three_point_five"),
                                           ("Greater than -2", "outcome", "above_negative_two")))


def _markdown(case, expected_review, result, source_kind):
    title, repo, issue = PUBLIC_CASES[case]
    passed, count = sum(check is True for check in result["checks"].values()), len(result["checks"])
    lines = ["## PatchTrial verification", "", f"**Case:** [{title}](https://github.com/{repo}/issues/{issue})",
             f"**Recomputed from receipt:** {result['status']} ({passed}/{count} checks passed)", f"**Evidence:** {source_kind}", "",
             f"- Baseline: `{expected_review['baseline_commit']}`", f"- Reference: `{expected_review['reference_commit']}`", "",
             "| Observation | Baseline | Reference |", "| --- | --- | --- |"]
    lines.extend(f"| {label} | {baseline} | {reference} |" for label, baseline, reference in _observations(case, result["evidence"]))
    return "\n".join((*lines, "", LIMITATION, ""))


def _guard_bytes(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_RECEIPT_BYTES, "Expected a non-empty receipt of at most 1 MiB")


def _check_pr(receipt, checksum):
    case = _object(receipt["case"], {"id"})["id"]
    _require(type(case) is str and case in CLI_CASES and
             receipt["status"] in ("VERIFIED", "HOLD") and receipt["reason"] is None and
             _matches(receipt["run_id"], HEX_32) and _time(receipt["started_at"]) and _time(receipt["finished_at"]),
             "Unsupported or incomplete Synapse PR receipt")
    source = _object(receipt["source"])
    kind = source.get("kind")
    _require(case != HELDOUT_CASE or kind == "local-pinned-pr", "Unexpected source for the held-out CLI replay")
    if kind == "local-pinned-pr":
        _require(source == {"kind": kind, "case_id": case}, "Malformed local PR source")
        scope = "Local CLI replay"
    elif kind in ("github-issue", "local-qa-fixture"):
        _source_kind({**source, "kind": "github-issue"}, None)
        scope = "Local QA issue fixture" if kind == "local-qa-fixture" else "Saved team PR receipt"
    elif kind == SNAPSHOT_KIND:
        _require(case == "datasette-1980" and _matches(source.get("team_id"), TEAM_ID), "Unexpected issue snapshot")
        try:
            _require(source == datasette_snapshot_source(source["team_id"]), "Issue snapshot did not match its pin")
        except (OSError, ValueError, KeyError):
            raise ReceiptCheckError("Saved issue snapshot did not match its reviewed bytes") from None
        scope = "Saved team PR receipt (canonical GitHub issue snapshot)"
    else:
        raise ReceiptCheckError("Unsupported Synapse PR source")
    _check_approval(receipt, local_cli=kind == "local-pinned-pr")
    review, result = _object(receipt["review"]), _object(receipt["result"])
    _require(review.get("case_id") == case and result.get("run_id") == receipt["run_id"]
             and result.get("status") == receipt["status"], "Synapse PR receipt identity disagrees")
    try:
        validate_review(review)
        _require(receipt_format(review) == (receipt["schema"], receipt["scope"]), "Receipt runtime and schema disagree")
        recomputed = _recompute(review, result.get("evidence"))
        expected = {**recomputed, "run_id": receipt["run_id"]}
        same = _canonical(result) == _canonical(expected) and recomputed["status"] == receipt["status"]
    except (OSError, ArithmeticError, AttributeError, KeyError, IndexError, RecursionError, TypeError, ValueError):
        raise ReceiptCheckError("Saved Synapse PR observations could not be recomputed") from None
    _require(same, "Saved Synapse PR checks or verdict disagreed with recomputation")
    case_title = {"datasette-1980": "Datasette #1980 / PR #2858", "kanboard-5376": "Kanboard #5376 / PR #5982",
                  HELDOUT_CASE: "Datasette #512 / PR #2985 (held-out, Apple Silicon)"}[case]
    markdown = (f"## PatchTrial PR replay\n\n**Case:** {case_title}\n\n"
                f"**Recomputed verdict:** {recomputed['status']} (`{recomputed['reason']}`)\n\n"
                f"- Baseline: `{review['baseline_commit']}`\n- Candidate: `{review['reference_commit']}`\n"
                f"- Approved catalog SHA-256: `{review['discovery']['catalog_sha256']}`\n"
                f"- App dispatches recorded: {recomputed['evidence']['dispatch_count']}\n\n{LIMITATION}\n")
    return CheckedReceipt(receipt["run_id"], case, recomputed["status"], recomputed["checks"], checksum, scope, markdown)


def _check(raw, checksum):
    receipt = _parse(raw)
    if receipt["schema"] in (PR_SCHEMA, LINUX_RUN_SCHEMA):
        return _check_pr(receipt, checksum)
    _require(receipt["schema"] == SCHEMA and receipt["scope"] == SCOPE, "Unsupported receipt format")
    case = _object(receipt["case"], {"id"})["id"]
    _require(type(case) is str and case in PUBLIC_CASES, "Unsupported receipt case")
    _require(receipt["status"] in ("VERIFIED", "HOLD") and receipt["reason"] is None
             and _matches(receipt["run_id"], HEX_32) and _time(receipt["started_at"]) and _time(receipt["finished_at"]),
             "Expected a completed receipt with verification evidence")
    review = _object(receipt["review"])
    image_id = _object(review.get("worker")).get("image_id")
    _require(_matches(image_id, PIN), "Missing immutable worker pin")
    source_kind = _source_kind(receipt["source"], image_id)
    _check_approval(receipt)
    try:
        expected = review_case(image_id, case)
    except (OSError, ValueError, WorkerError):
        raise ReceiptCheckError("Pinned local review inputs are unavailable") from None
    _require(_canonical(expected) == _canonical(review), "Receipt does not match the pinned review")
    result = _object(receipt["result"], {"status", "reason", "checks", "evidence", "run_id"})
    evidence = _object(result["evidence"])
    _require(result["run_id"] == receipt["run_id"] and result["status"] == receipt["status"]
             and evidence.get("schema") == EVIDENCE_SCHEMA and evidence.get("case_id") == case,
             "Receipt result and evidence do not match the run")
    # Normalized team evidence retains the captures and provenance the host
    # verifier consumes. Restore only its wire-schema tag; never trust derived
    # comparisons, observations, outcome labels, or checks in the saved result.
    try:
        recomputed = verify_job({**evidence, "schema": expected["worker"]["schema"]}, case)
        same = _canonical(recomputed) == _canonical({k: v for k, v in result.items() if k != "run_id"})
    except (ArithmeticError, AttributeError, KeyError, IndexError, RecursionError, TypeError, ValueError, WorkerError):
        raise ReceiptCheckError("Saved observations could not be recomputed") from None
    _require(recomputed["evidence"] and same, "Saved observations or verdict disagree with the pinned verifier")
    return CheckedReceipt(receipt["run_id"], case, recomputed["status"], recomputed["checks"], checksum,
                          source_kind, _markdown(case, expected, recomputed, source_kind))


def check_journal_receipt(raw: bytes) -> CheckedReceipt:
    """Validate bytes read directly from the local journal, no external digest assertion."""
    _guard_bytes(raw)
    return _check(raw, sha256(raw).hexdigest())


def verify_receipt(raw: bytes, expected_sha256: str) -> CheckedReceipt:
    """Compare the download bytes to an independently supplied digest before parsing."""
    _guard_bytes(raw)
    _require(_matches(expected_sha256, HEX_64), "Expected a SHA-256 of exactly 64 lowercase hex digits")
    checksum = sha256(raw).hexdigest()
    _require(compare_digest(checksum, expected_sha256), "Receipt SHA-256 does not match the expected digest")
    return _check(raw, checksum)


def read_receipt(path: Path) -> bytes:
    """Bound local reads; do not follow symlinks or wait on pipes or devices."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ReceiptCheckError("Choose a regular local receipt file")
            raw = stream.read(MAX_RECEIPT_BYTES + 1)
    except OSError:
        raise ReceiptCheckError("Unable to read the local receipt file") from None
    _guard_bytes(raw)
    return raw
