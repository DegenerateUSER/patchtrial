"""Generate the synthetic judge receipts from pinned public inputs; no replay or network."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from uuid import NAMESPACE_URL, uuid5


ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from benchmarks import kanboard
from patchtrial.benchmark_verdict import SCHEMA as COMPARISON_SCHEMA
from patchtrial.fixtures import digest
from patchtrial.kanboard_tool_pin import tool_provenance
from patchtrial.offline_receipt import SCHEMA, SCOPE, verify_receipt
from patchtrial.run_store import receipt_text
from patchtrial.synapse_capture import ARTIFACT_SHA256, KANBOARD_TOOL, SYNAPSE_VERSION, TOOL, kanboard_move_arguments
from patchtrial.team_worker import ARCHIVE_SHA256, CAPTURE_SCHEMA, CASE, CASE_ID, review_case, verify_job


OUTPUT_DIR = ROOT / "frontend" / "public" / "judge-samples"
STAMP = "2026-01-01T00:00:00+00:00"
OPERATOR = "fictional-demo-reviewer"
DOWNLOAD_BANNER = "> **Synthetic sample.** These observations were constructed offline; no app was run.\n\n"


def _comparison_pins(case_id, baseline, reference, seed_sha256):
    # Only provenance is supplied here; verify_job rebuilds the comparison and verdict.
    return {
        "schema": COMPARISON_SCHEMA, "case_id": case_id, "seed_sha256": seed_sha256,
        "baseline_commit": baseline, "reference_commit": reference,
        "builds": {role: {"commit": commit, "seed_sha256": seed_sha256}
                   for role, commit in (("baseline", baseline), ("reference", reference))},
    }


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sql_observation(state):
    return {"raw": _json(state), "state": state}


def _kanboard_envelope(reference_hours):
    seed = kanboard.reviewed_seed()
    moved = kanboard.reviewed_expectations()["fixed"]
    arguments = kanboard_move_arguments()
    captures = {}
    for role, hours in (("baseline", 0), ("reference", reference_hours)):
        # Separate deterministic PHP and SQLite readbacks of the same move.
        output = {"moved": True, **arguments, "time_estimated": hours}
        stdout = _json(output)
        after = kanboard.reviewed_seed()
        after["tasks"][0][2] = arguments["column_id"]
        after["tasks"][0][5] = hours
        after.update(subtasks=moved["subtasks"], timers=moved["timers"])
        captures[role] = {
            "source_archive_sha256": kanboard.ARCHIVES[role],
            "before_sql": _sql_observation(seed), "after_sql": _sql_observation(after),
            "calls": [{"step": kanboard.MOVE_STEP, "tool": KANBOARD_TOOL, "bridge_http": 200,
                       "arguments": arguments, "duration_ms": 17, "output": output,
                       "cli": {"transport": "local-php-cli", "exit_code": 0, "stdout": stdout,
                               "stdout_sha256": sha256(stdout.encode("utf-8")).hexdigest()}}],
        }
    return {
        "schema": kanboard.TYPED_CAPTURE_SCHEMA, "case_id": kanboard.CASE_ID,
        "fixture_inputs": kanboard.INPUTS, "synapse_cli_version": SYNAPSE_VERSION, **tool_provenance(),
        "captures": captures,
        "comparison": _comparison_pins(kanboard.CASE_ID, kanboard.BASELINE, kanboard.REFERENCE, digest(seed)),
    }


def _datasette_envelope():
    sql = (ROOT / "benchmarks" / "fixtures" / CASE.fixture).read_bytes()
    if sha256(sql).hexdigest() != CASE.fixture_sha256:
        raise ValueError("Unexpected public Datasette fixture digest")
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(sql.decode("utf-8"))
        rows = db.execute("SELECT id, value FROM adjusted ORDER BY id").fetchall()
    captures = {}
    for role, archive in ARCHIVE_SHA256.items():
        calls = []
        for step, threshold in zip(CASE.steps, ("2", "3.5", "-2"), strict=True):
            # The constructed baseline loses the decimal and negative filter rows.
            reported = [{"id": row_id, "value": value} for row_id, value in rows if value > float(threshold)]
            if role == "baseline" and step != "control":
                reported = []
            calls.append({
                "step": step, "tool": TOOL, "bridge_http": 200,
                "app": {"method": "GET", "path": f"/readings/adjusted.json?value__gt={threshold}&_sort=id",
                        "status": 200, "body": {"ok": True, "truncated": False, "next": None,
                                                "next_url": None, "rows": reported}},
            })
        captures[role] = {"source_archive_sha256": archive, "calls": calls, "state": {"sqlite_unchanged": True}}
    return {
        "schema": CAPTURE_SCHEMA, "case_id": CASE_ID, "fixture_sha256": CASE.fixture_sha256,
        "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256, "captures": captures,
        "comparison": _comparison_pins(CASE_ID, CASE.baseline, CASE.reference, digest(rows)),
    }


def _receipt(sample_id, title, number, envelope):
    case_id = envelope["case_id"]
    result = verify_job(envelope, case_id)
    if not result["evidence"]:
        raise ValueError(f"{sample_id}: synthetic captures could not be verified ({result['reason']})")

    # Pin the retained, normalized captures themselves, not any OCI image or runtime.
    capture_sha256 = digest(result["evidence"]["captures"])
    review = review_case("sha256:" + capture_sha256, case_id)
    url = f"https://example.invalid/judge-samples/{sample_id}"
    ids = {kind: uuid5(NAMESPACE_URL, f"{url}/{kind}").hex for kind in ("run", "proposal", "approval")}
    source = {
        "kind": "local-retained-capture-fixture", "team_id": "fictional-demo-team",
        "repository": "fictional-demo-tracker/judge-fixtures", "repository_id": 900_000_000_001,
        "number": number, "github_id": 900_010_000_000 + number, "title": f"Synthetic sample: {title}",
        "state": "closed", "updated_at": STAMP, "fetched_at": STAMP, "url": url,
        "capture_sha256": capture_sha256, "worker_pin_kind": "sha256-of-retained-capture-not-container-image",
        "note": "Synthetic sample constructed from pinned public inputs. No app was run; the source and review identity are fictitious.",
    }
    approval = {
        "kind": "team-operator", "approval_id": ids["approval"], "operator": OPERATOR,
        "approved_at": STAMP, "proposal_id": ids["proposal"],
        "proposal_sha256": digest({"schema": "patchtrial-team-proposal/v1", "proposal_id": ids["proposal"],
                                   "operator": OPERATOR, "source": source, "review": review}),
    }
    approval["approval_sha256"] = digest(approval)
    return {
        "schema": SCHEMA, "scope": SCOPE, "case": {"id": case_id}, "run_id": ids["run"],
        "source": source, "review": review, "approval": approval, "status": result["status"], "reason": None,
        "started_at": STAMP, "finished_at": STAMP, "result": {**result, "run_id": ids["run"]},
    }


def _bundle() -> dict[str, bytes]:
    specs = (
        ("kanboard-fixed", "Kanboard saved-estimate fix", 9_100_101, _kanboard_envelope(5)),
        ("datasette-fixed", "Datasette decimal-filter fix", 9_100_102, _datasette_envelope()),
        ("kanboard-noop", "Kanboard move without the estimate fix", 9_100_103, _kanboard_envelope(0)),
    )
    files = {}
    samples = []
    for sample_id, title, number, envelope in specs:
        raw = receipt_text(_receipt(sample_id, title, number, envelope)).encode("utf-8")
        checksum = sha256(raw).hexdigest()
        checked = verify_receipt(raw, checksum)
        filename = f"{sample_id}.json"
        files[filename] = raw
        files[f"{sample_id}.md"] = (DOWNLOAD_BANNER + checked.markdown).encode("utf-8")
        # Keep the inline text verbatim for consumers comparing against the official CLI.
        samples.append({"id": sample_id, "file": filename, "sha256": checksum, "verdict": checked.verdict,
                        "markdown": checked.markdown})
    files["manifest.json"] = receipt_text({"samples": samples}).encode("utf-8")
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="Directory for the generated bundle")
    parser.add_argument("--check", action="store_true", help="Check for bundle drift without writing")
    args = parser.parse_args()
    output = args.output_dir
    if output.is_symlink():
        parser.error("The sample output directory must not be a symlink")
    files = _bundle()
    paths = {name: output / name for name in files}
    if args.check:
        names = {path.name for path in output.iterdir()} if output.is_dir() else set()
        drift = names.symmetric_difference(files)
        for name in names & files.keys():
            path = paths[name]
            if path.is_symlink() or not path.is_file() or path.read_bytes() != files[name]:
                drift.add(name)
        if drift:
            parser.error(f"Judge sample drift: {', '.join(sorted(drift))}")
        return 0
    if any(path.is_symlink() for path in paths.values()):
        parser.error("The sample output files must not be symlinks")
    output.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        paths[name].write_bytes(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
