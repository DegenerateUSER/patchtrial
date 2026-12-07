"""Verify a saved private QA replica receipt without network access or replay."""
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import re

from .benchmark_verdict import _validate_json, loads_evidence_json
from .fixtures import digest
from .self_host_github import branch_name
from .self_host_profile import REVIEWED_REFERENCE_TREE
from .self_host_replica import QAReplica, canonical_archive_hashes, check_replica_capture, qa_replica_plan

_SCHEMA = "patchtrial-self-host/v1"
_MAX_RECEIPT_BYTES = 384 * 1024
_RECEIPT_KEYS = {"schema", "receipt_id", "recorded_at", "approval", "approval_sha256", "candidate", "candidate_sha256",
                 "decision", "decision_sha256", "source_archive_sha256", "model_calls", "capture", "status", "reason",
                 "observed", "mcp_calls"}
_ISSUE_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_INCOMPLETE = {"status": "HOLD", "reason": "The fixed local check did not produce complete, matching evidence.",
               "observed": None, "mcp_calls": None}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _object(value, keys):
    _require(type(value) is dict and value.keys() == keys, "Malformed QA replica receipt record")
    return value


def _hex(value, digits):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{digits}}}", value) is not None


def _timestamp(value):
    if type(value) is not str or len(value) > 40 or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def _approved_plan(approval, replica):
    _object(approval, {"schema", "id", "at", "action", "proposal_sha256", "proposal"})
    _require(approval["schema"] == _SCHEMA and _hex(approval["id"], 32) and _timestamp(approval["at"])
             and approval["action"] == "approve-reviewed-functional-plan", "Invalid QA replica approval")
    proposal = _object(approval["proposal"], {"schema", "id", "repository", "baseline", "bug", "plan"})
    _require(proposal["schema"] == _SCHEMA and _hex(proposal["id"], 32), "Invalid QA replica proposal")
    _require(approval["proposal_sha256"] == digest(proposal), "QA replica proposal digest does not match")

    repo = _object(proposal["repository"], {"id", "repository", "url", "default_branch", "private"})
    branch = repo["default_branch"]
    _require(type(repo["id"]) is int and type(branch) is str and 0 < len(branch) <= 240 and branch.isprintable(),
             "Invalid QA replica repository metadata")
    bug = _object(proposal["bug"], {"kind", "github_id", "number", "repository", "url", "state", "updated_at"})
    updated = bug["updated_at"]
    _require(type(bug["github_id"]) is int and type(bug["number"]) is int and bug["state"] in ("open", "closed")
             and _timestamp(updated) and _ISSUE_TIMESTAMP.fullmatch(updated),
             "Invalid QA replica issue metadata")
    baseline = _object(proposal["baseline"], {"kind", "value", "commit", "tree"})
    if baseline["kind"] == "branch":
        branch_name(baseline["value"])
    else:
        _require(baseline["kind"] == "commit" and baseline["value"] == replica.baseline_commit,
                 "Invalid QA replica baseline revision")
    plan = qa_replica_plan(replica, repo, baseline, bug)
    # JSON digests distinguish booleans and floats from integer fixture values.
    _require(plan is not None and digest(plan) == digest(proposal["plan"]),
             "Proposal does not match the enrolled QA replica and plan")
    return plan, baseline


def _check_decision(receipt, replica, plan, baseline):
    approval, candidate = receipt["approval"], receipt["candidate"]
    _object(candidate, {"schema", "id", "approval_sha256", "source", "candidate"})
    _require(candidate["schema"] == _SCHEMA and _hex(candidate["id"], 32) and candidate["source"] == "developer",
             "Invalid QA replica candidate record")
    selected = _object(candidate["candidate"], {"kind", "branch", "snapshot_id", "commit", "tree"})
    _require(selected["kind"] == "github_branch" and selected["snapshot_id"] is None
             and selected["commit"] == replica.candidate_commit and selected["tree"] == REVIEWED_REFERENCE_TREE,
             "Candidate does not match the enrolled QA replica commit and tree")
    branch = branch_name(selected["branch"])
    _require(baseline["kind"] != "branch" or branch != baseline["value"],
             "QA replica candidate must use a different branch than the baseline")

    approval_sha, candidate_sha = digest(approval), digest(candidate)
    _require(receipt["approval_sha256"] == candidate["approval_sha256"] == approval_sha
             and receipt["candidate_sha256"] == candidate_sha, "QA replica approval or candidate digest does not match")
    decision = {"schema": _SCHEMA, "action": "verify-reviewed-developer-source", "receipt_id": receipt["receipt_id"],
                "approval_sha256": approval_sha, "candidate_sha256": candidate_sha, "source": "developer",
                "commit": replica.candidate_commit, "tree": REVIEWED_REFERENCE_TREE,
                "runtime_comparison_sha256": digest(plan["runtime_comparison"])}
    _require(receipt["decision"] == decision and receipt["decision_sha256"] == digest(decision),
             "QA replica decision or digest does not match")


def _check_evidence(receipt):
    archives, capture = receipt["source_archive_sha256"], receipt["capture"]
    _require(archives == canonical_archive_hashes() or (archives is None and capture is None),
             "QA replica archive hashes do not match")
    if capture is None:
        checked = _INCOMPLETE
    else:
        try:
            checked = check_replica_capture(capture, archives)
        except (ArithmeticError, AttributeError, LookupError, RecursionError, TypeError, ValueError):
            raise ValueError("Saved QA replica capture could not be recomputed") from None
    claimed = {key: receipt[key] for key in _INCOMPLETE}
    _require(digest(claimed) == digest(checked), "QA replica receipt verdict does not match the evidence")
    return checked


def verify_replica_receipt(raw: bytes, expected_sha256: str, replica: QAReplica) -> dict:
    """Check saved bytes against independent pins; never attest to remote metadata."""
    _require(type(raw) is bytes and 0 < len(raw) <= _MAX_RECEIPT_BYTES,
             "Expected nonempty QA replica receipt bytes of at most 384 KiB")
    _require(_hex(expected_sha256, 64), "Expected a SHA-256 of exactly 64 lowercase hex digits")
    checksum = sha256(raw).hexdigest()
    _require(compare_digest(checksum, expected_sha256), "QA replica receipt SHA-256 does not match")
    _require(isinstance(replica, QAReplica), "Expected independently enrolled QA replica pins")
    try:
        receipt = loads_evidence_json(raw)
        _validate_json(receipt)
    except (ValueError, RecursionError):
        raise ValueError("Malformed QA replica receipt JSON") from None
    _object(receipt, _RECEIPT_KEYS)
    _require(receipt["schema"] == _SCHEMA and _hex(receipt["receipt_id"], 32) and _timestamp(receipt["recorded_at"])
             and type(receipt["model_calls"]) is int and receipt["model_calls"] == 0,
             "Invalid QA replica receipt identity or model use")

    plan, baseline = _approved_plan(receipt["approval"], replica)
    _check_decision(receipt, replica, plan, baseline)
    checked = _check_evidence(receipt)
    return {**checked, "receipt_id": receipt["receipt_id"], "receipt_sha256": checksum,
            "limitation": "Offline comparison of saved evidence, not a replay or signed attestation of GitHub metadata."}
