"""Offline verification of exact Linkding trial receipt bytes and controls."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

from rules import CASE, SCOPE, digest, is_digest, require, verdict

SCHEMA = "patchtrial-linkding-read-only-local/v1"


def file_digests(directory, filenames):
    return {name: sha256((directory / name).read_bytes()).hexdigest() for name in filenames}


def load(path):
    def object_pairs(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs), "Duplicate JSON key")
        return value

    with path.open("rb") as stream:
        raw = stream.read(1_048_577)
    require(0 < len(raw) <= 1_048_576, "Invalid evidence size")
    return raw, json.loads(raw, object_pairs_hook=object_pairs)


def stamps(order):
    parsed = [datetime.fromisoformat(value) for value in order]
    return all(stamp.utcoffset() is not None for stamp in parsed) and parsed == sorted(parsed)


def verify(path, expected_sha256, directory=None):
    raw, r = load(path)
    actual = sha256(raw).hexdigest()
    require(is_digest(expected_sha256) and actual == expected_sha256, "Exact receipt bytes do not match the supplied hash")
    require(r.keys() == {"schema", "scope", "run_id", "case_id", "review", "approval", "started_at", "finished_at", "evidence", "result"}
            and (r["schema"], r["scope"], r["case_id"]) == (SCHEMA, SCOPE, CASE), "Unsupported receipt")
    require(isinstance(r["run_id"], str) and len(r["run_id"]) == 32
            and is_digest(r["run_id"] * 2), "Invalid run ID")
    approval = r["approval"]
    material = {"kind": "local-cli", "proposal_sha256": digest(r["review"]), "approved_at": r["started_at"]}
    require(approval == material | {"approval_sha256": digest(material)}, "Receipt approval does not bind the proposal")
    require(stamps((r["started_at"], r["finished_at"])), "Invalid receipt timing")
    if directory is not None:
        require(file_digests(directory, r["review"]["files"]) == r["review"]["files"], "Reviewed adapter bytes changed")
    result = verdict(r["review"], r["evidence"])
    require(result == r["result"], "Recorded verdict differs from offline replay")
    return {"mode": r["review"]["mode"], "run_id": r["run_id"], "receipt_sha256": actual, **result}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: verify.py RECEIPT SHA256")
    try:
        print(json.dumps(verify(Path(sys.argv[1]), sys.argv[2], Path(__file__).resolve().parent), sort_keys=True))
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise SystemExit(f"Verification failed: {error}") from error
