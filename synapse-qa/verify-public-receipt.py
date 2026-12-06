"""Recompute an exported QA receipt using an installed PatchTrial source checkout."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from patchtrial.benchmark_verdict import loads_evidence_json
from patchtrial.offline_receipt import read_receipt
from patchtrial.pr_review import LINUX_RUN_SCHEMA, LINUX_SCOPE, _recompute, receipt_format, validate_review


SCHEMA = "patchtrial-public-qa-receipt/v1"
CASES = {
    "datasette-1980": "https://github.com/simonw/datasette/issues/1980",
    "kanboard-5376": "https://github.com/kanboard/kanboard/issues/5376",
}
OUTCOMES = {
    "fix": ("fix", "VERIFIED", "REFERENCE_RESTORED_EXPECTED_OUTCOME", 2),
    "noop": ("noop", "HOLD", "REFERENCE_OUTCOME_MISMATCH", 2),
    "stale": ("fix", "HOLD", "STALE_SYNAPSE_CATALOG", 0),
}


def verify(raw, expected_sha256):
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError("Download SHA-256 does not match")
    receipt = loads_evidence_json(raw)
    if (type(receipt) is not dict or set(receipt) != {
        "schema", "origin_receipt_sha256", "case", "upstream_issue", "control", "review", "result",
    } or receipt["schema"] != SCHEMA or not re.fullmatch("[a-f0-9]{64}", receipt["origin_receipt_sha256"])):
        raise ValueError("Unexpected public receipt format")
    case, control, review, result = (receipt[key] for key in ("case", "control", "review", "result"))
    if CASES.get(case) != receipt["upstream_issue"] or review.get("case_id") != case:
        raise ValueError("Unexpected upstream issue or review case")
    validate_review(review)
    if receipt_format(review) != (LINUX_RUN_SCHEMA, LINUX_SCOPE):
        raise ValueError("Review does not use the pinned Linux QA runtime")
    recomputed = _recompute(review, result["evidence"])
    actual = (review["candidate"], recomputed["status"], recomputed["reason"],
              recomputed["evidence"]["dispatch_count"])
    if recomputed != result or OUTCOMES.get(control) != actual:
        raise ValueError("Receipt evidence and recomputed result differ")
    return {"case": case, "control": control, "verdict": recomputed["status"],
            "reason": recomputed["reason"], "app_dispatches": actual[3], "sha256": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(read_receipt(args.receipt), args.sha256), indent=2))
    except (KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"Receipt check failed: {error}\n")
