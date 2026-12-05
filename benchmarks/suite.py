"""Run the built-in historical comparisons serially and retain every disposition."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from patchtrial.benchmark_verdict import evaluate
from .cases import CASES
from .run import git, replay


SCHEMA = "patchtrial-curated-suite/v1"
CAPTURE_SCHEMA = "patchtrial-synapse-capture/v2"
STATUSES = ("PENDING", "RUNNING", "VERIFIED", "SETUP_FAILED", "RUNTIME_FAILED", "NOT_REPRODUCED",
            "HOLD", "REJECTED", "INTERRUPTED")
DEFAULT_CASES = ("linkding-1372", "datasette-1681")


class SetupError(RuntimeError):
    """A local prerequisite for a pinned replay is not available."""


def run_case(case_id, repo, python, scratch):
    case = CASES[case_id]
    try:
        repo = repo.resolve(strict=True)
        python = python.absolute()  # Keep the venv entry path, not its resolved interpreter symlink.
        if (not repo.is_dir() or not python.is_file() or not os.access(python, os.X_OK) or
                not (python.parent.parent / "pyvenv.cfg").is_file()):
            raise ValueError("Expected a trusted local bare repo and dedicated app venv")
        with TemporaryDirectory(prefix="patchtrial-suite-setup-", dir=scratch) as directory:
            home = Path(directory)
            if git(repo, home, "rev-parse", "--is-bare-repository").strip() != b"true":
                raise ValueError("Expected a local bare Git repository")
            for revision in (case.baseline, case.reference):
                git(repo, home, "cat-file", "-e", revision + "^{commit}")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SetupError(str(exc)) from exc
    with TemporaryDirectory(prefix="patchtrial-curated-", dir=scratch) as directory:
        return replay(case_id, repo, python, Path(directory).resolve())


def _json(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def _summary(output, cases):
    counts = dict.fromkeys(STATUSES, 0)
    for item in cases.values():
        counts[item["status"]] += 1
    report = {"schema": SCHEMA, "scope": "curated upstream comparisons, not agent repair or execution approval",
              "complete": not any(counts[name] for name in ("PENDING", "RUNNING", "INTERRUPTED")),
              "total": len(cases), "order": list(cases), "counts": counts, "cases": cases}
    # Readers see either the prior snapshot or the complete next one.
    with NamedTemporaryFile(prefix=".summary-", dir=output, delete=False) as handle:
        path = Path(handle.name)
        try:
            handle.write(_json(report))
            handle.close()
            path.replace(output / "summary.json")
        finally:
            path.unlink(missing_ok=True)


def _prepare_capture(case_id, captured):
    case = CASES[case_id]
    if (type(captured) is not dict or captured.get("schema") != CAPTURE_SCHEMA or
            captured.get("case_id") != case_id):
        raise ValueError("Unexpected capture identity from the local runner")
    packet = captured.get("comparison")
    if type(packet) is not dict:
        raise ValueError("Missing comparison packet from the local runner")
    verdict = evaluate(packet)
    if (verdict["case_id"] != case_id or packet["baseline_commit"] != case.baseline or
            packet["reference_commit"] != case.reference or verdict != captured.get("verdict")):
        raise ValueError("Capture does not match the pinned case and recomputed verdict")
    data = _json(captured)
    filename = f"{case_id}.json"
    status = ("NOT_REPRODUCED" if verdict["reason"] == "EXPECTED_FAILURE_NOT_REPRODUCED" else verdict["verdict"])
    return data, {"status": status, "verdict": verdict["verdict"], "verdict_reason": verdict["reason"],
                  "evidence_file": filename, "evidence_sha256": sha256(data).hexdigest()}


def _diagnostic(exc):
    # Keep failing-run logs bounded. Do not include process environments.
    cause = exc.__cause__
    message = " ".join(str(exc).split())
    if cause is not None and str(cause) != str(exc):
        message += ": " + " ".join(str(cause).split())
    return (message or type(exc).__name__)[:1600]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for app in dict.fromkeys(case.app for case in CASES.values()):
        parser.add_argument(f"--{app}-git-dir", type=Path, help="Trusted local bare repository")
        parser.add_argument(f"--{app}-python", type=Path, help="Trusted dedicated venv interpreter")
    parser.add_argument("--case", action="append", choices=CASES, help="Select a curated case, repeatable")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing directory for disposable state")
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for evidence and summary.json")
    args = parser.parse_args(argv)
    selected = {case_id: CASES[case_id] for case_id in args.case or DEFAULT_CASES}
    for app in {case.app for case in selected.values()}:
        if getattr(args, f"{app}_git_dir") is None or getattr(args, f"{app}_python") is None:
            parser.error(f"--{app}-git-dir and --{app}-python are required for selected {app} cases")
    cases = {case_id: {"app": case.app, "baseline_commit": case.baseline, "reference_commit": case.reference,
                      "status": "PENDING"} for case_id, case in selected.items()}
    try:
        args.output_dir.mkdir(mode=0o700)
        _summary(args.output_dir, cases)
        for case_id, item in cases.items():
            app = item["app"]
            item["status"] = "RUNNING"
            _summary(args.output_dir, cases)
            try:
                captured = run_case(case_id, getattr(args, f"{app}_git_dir"), getattr(args, f"{app}_python"), args.scratch)
                data, disposition = _prepare_capture(case_id, captured)
            except KeyboardInterrupt:
                item.update(status="INTERRUPTED", diagnostic="Local suite interrupted")
                _summary(args.output_dir, cases)
                return 130
            except SetupError as exc:
                item.update(status="SETUP_FAILED", diagnostic=_diagnostic(exc))
            # Isolate a faulty curated adapter, not storage failures or process-exit signals.
            except Exception as exc:
                item.update(status="RUNTIME_FAILED", diagnostic=_diagnostic(exc))
            else:
                with (args.output_dir / disposition["evidence_file"]).open("xb") as handle:
                    handle.write(data)
                item.update(disposition)
            _summary(args.output_dir, cases)
    except OSError as exc:
        print(f"Curated suite could not save its report: {exc}", file=sys.stderr)
        return 1
    final = {item["status"] for item in cases.values()}
    if final == {"VERIFIED"}:
        return 0
    return 1 if final & {"SETUP_FAILED", "RUNTIME_FAILED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
