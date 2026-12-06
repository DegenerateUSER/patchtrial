"""Compare trusted, captured functional observations without executing an app."""
import argparse
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
import sys


SCHEMA = "patchtrial-functional-comparison/v1"
PREPARATION_SCHEMA = "patchtrial-datasette-vm-pair/v1"
PREPARATION_FIELDS = {"schema", "case_id", "scratch_removed", "status", "images", "seed_sha256",
                      "comparison_verdicts"}
MAX_PACKET_BYTES = 256 * 1024
MAX_JSON_DEPTH = 64
PACKET_FIELDS = {"schema", "case_id", "baseline_commit", "reference_commit", "seed_sha256", "expectations", "builds"}
EXPECTATION_FIELDS = {"control", "baseline", "fixed"}
BUILD_FIELDS = {"commit", "seed_sha256", "control", "outcome"}
SURROGATE = re.compile(r"[\ud800-\udfff]")


def _validate_json(value, depth=0):
    if depth > MAX_JSON_DEPTH:
        raise ValueError("Evidence exceeds the JSON nesting limit")
    kind = type(value)
    if value is None or kind in (bool, int):
        return
    if kind is float:
        if not math.isfinite(value):
            raise ValueError("Nonfinite JSON number")
    elif kind is str:
        if SURROGATE.search(value):
            raise ValueError("Unexpected Unicode surrogate in JSON string")
    elif kind is list:
        for item in value:
            _validate_json(item, depth + 1)
    elif kind is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Evidence must use JSON-native types and string keys")
            _validate_json(key, depth + 1)
            _validate_json(item, depth + 1)
    else:
        raise ValueError("Evidence must use JSON-native types and string keys")


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _hex(value, length):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _record(value):
    return value if isinstance(value, dict) else {}


def evaluate(packet):
    """Compare JSON-native observations and expectations; do not authenticate either."""
    _validate_json(packet)
    if not isinstance(packet, dict) or set(packet) != PACKET_FIELDS or packet["schema"] != SCHEMA:
        raise ValueError(f"Expected an exact {SCHEMA} packet")
    case_id = packet["case_id"]
    if not isinstance(case_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", case_id):
        raise ValueError("Expected a lowercase case ID of at most 80 characters")
    base, fix, seed = (packet[key] for key in ("baseline_commit", "reference_commit", "seed_sha256"))
    if not (_hex(base, 40) and _hex(fix, 40) and base != fix and _hex(seed, 64)):
        raise ValueError("Expected distinct full lowercase commit IDs and a fixture SHA-256")
    expected = _record(packet["expectations"])
    if set(expected) != EXPECTATION_FIELDS or not all(_record(value) for value in expected.values()):
        raise ValueError("Control, baseline and fixed expectations must be nonempty objects")
    if (set(expected["baseline"]) != set(expected["fixed"]) or
            _encoded(expected["baseline"]) == _encoded(expected["fixed"])):
        raise ValueError("Baseline and fixed expectations must cover the same checks and differ in outcome")

    builds = _record(packet["builds"])
    baseline, reference = (_record(builds.get(role)) for role in ("baseline", "reference"))
    provenance_matches = (set(builds) == {"baseline", "reference"} and
                          baseline.keys() == BUILD_FIELDS == reference.keys() and
                          baseline.get("commit") == base and reference.get("commit") == fix and
                          baseline.get("seed_sha256") == seed == reference.get("seed_sha256"))
    control = _encoded(expected["control"])
    baseline_control_matches = _encoded(baseline.get("control")) == control
    reference_control_matches = _encoded(reference.get("control")) == control
    baseline_reproduces = _encoded(baseline.get("outcome")) == _encoded(expected["baseline"])
    actual = _record(reference.get("outcome"))
    reference_matches = _encoded(actual) == _encoded(expected["fixed"])
    verdict = "HOLD"
    if not provenance_matches:
        reason = "PROVENANCE_MISMATCH"
    elif not (baseline_control_matches and reference_control_matches):
        reason = "CONTROL_MISMATCH"
    elif not baseline_reproduces:
        reason = "EXPECTED_FAILURE_NOT_REPRODUCED"
    elif not expected["fixed"].keys() <= actual.keys():
        reason = "REFERENCE_OUTCOME_INCOMPLETE"
    elif not reference_matches:
        verdict, reason = "REJECTED", "REFERENCE_OUTCOME_MISMATCH"
    else:
        verdict, reason = "VERIFIED", "REFERENCE_RESTORED_EXPECTED_OUTCOME"
    return {
        "schema": "patchtrial-functional-verdict/v1",
        "scope": "comparison of supplied observations; not an attestation or approval",
        "case_id": case_id,
        "verdict": verdict,
        "reason": reason,
        "checks": {
            "provenance_matches": provenance_matches,
            "baseline_control_matches": baseline_control_matches,
            "reference_control_matches": reference_control_matches,
            "baseline_reproduces": baseline_reproduces,
            "reference_matches": reference_matches,
        },
        "input_sha256": sha256(_encoded(packet)).hexdigest(),
    }


def _unique_object(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("Duplicate JSON object key")
        output[key] = value
    return output


def _nonfinite(_):
    raise ValueError("Nonfinite JSON number")


def _float(text):
    value = float(text)
    if not math.isfinite(value):
        return _nonfinite(text)
    # The digest and comparisons serialize floats using their shortest
    # round-trip decimal. Reject a distinct numeric value instead of rounding it.
    error = "Lossy JSON number: decimal value does not round-trip"
    try:
        if Decimal(text) == Decimal(repr(value)):
            return value
    except InvalidOperation as exc:
        raise ValueError(error) from exc
    raise ValueError(error)


def loads_evidence_json(raw: bytes):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_float=_float, parse_constant=_nonfinite)


def read_packet(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Evidence must be a regular local file")
        raw = stream.read(MAX_PACKET_BYTES + 1)
    if len(raw) > MAX_PACKET_BYTES:
        raise ValueError("Evidence packet exceeds 256 KiB")
    return loads_evidence_json(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="Local evidence packet from a trusted capture workflow")
    args = parser.parse_args()
    try:
        packet = read_packet(args.evidence)
        if (isinstance(packet, dict) and packet.keys() == PREPARATION_FIELDS
                and packet["schema"] == PREPARATION_SCHEMA and packet["status"] == "PREPARED_NOT_RUN"
                and packet["comparison_verdicts"] == {}):
            _validate_json(packet)
            raise ValueError("PREPARED_NOT_RUN records image preparation only; pass a captured functional comparison packet")
        result = evaluate(packet)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Benchmark input rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
