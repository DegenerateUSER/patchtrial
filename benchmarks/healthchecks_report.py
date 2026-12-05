"""Replay the pinned Healthchecks #1236 monthly report through local Synapse."""
import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile

from patchtrial.benchmark_verdict import SCHEMA, evaluate
from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

from .run import extract, git


HERE = Path(__file__).resolve().parent
CASE_ID = "healthchecks-1236"
BASELINE = "5e274e6aebf71fa69f83cd29fadf10fb40fba7a2"
REFERENCE = "3bc1d12f92ee06948ccb8f851fa695f866cebab4"
ARCHIVES = {
    "baseline": "137662e44e432b05f849d1dbd1faa8dc8ee1dd80ff9f894a1b838ff9b3f4c8e9",
    "reference": "185cf527beb9a4cb661095ce6f908763b9159266adc7a84170e53207d838d4a4",
}
SOURCES = ("hc", "templates", "CHANGELOG.md", "LICENSE", "requirements.txt")
PROFILE = "kanboard-5376-offline.sb"
PROFILE_SHA256 = "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846"
DATABASE = "fixture.sqlite3"
MONTHS = ("2025-11-01", "2025-12-01")
HEADER = ["Status", "Name", "Oct. 2025", "Nov. 2025"]
SUBJECT = "Monthly Report"
REPLY_LIMIT = 8192


def read_sqlite(path):
    original = path.read_bytes()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        integrity, = connection.execute("PRAGMA quick_check").fetchone()
        checks = connection.execute(
            "SELECT name, date(created), last_ping, status FROM api_check ORDER BY name"
        ).fetchall()
        profile = connection.execute("SELECT reports, tz, date(next_report_date) FROM accounts_profile").fetchall()
        flips, = connection.execute("SELECT count(*) FROM api_flip").fetchone()
    if path.read_bytes() != original:
        raise ValueError("Read-only SQLite query changed the report fixture")
    return {"integrity": integrity, "checks": [list(check) for check in checks],
            "profile": [list(row) for row in profile], "flips": flips}


def expectations(seed):
    expected_seed = {
        "integrity": "ok",
        "checks": [["New check", "2025-11-10", "2025-11-30 23:00:00", "up"],
                   ["Older control", "2025-09-15", "2025-11-30 23:00:00", "up"]],
        "profile": [["monthly", "UTC", "2025-12-01"]],
        "flips": 0,
    }
    if seed != expected_seed:
        raise ValueError("Unexpected Healthchecks seed")
    # A healthy seeded check contributes a cell only for months in which it existed.
    monthly = {name: ["All good!" if created < end else "" for end in MONTHS]
               for name, created, _, _ in seed["checks"]}
    return {
        "control": {"subject": SUBJECT, "header": HEADER, "older": ["up", *monthly["Older control"]]},
        "baseline": {"new": ["up", "All good!"]},
        "fixed": {"new": ["up", *monthly["New check"]]},
    }


def observe(report):
    if report.get("handled") is not True or type(report.get("text")) is not str:
        raise ValueError("Expected a complete Healthchecks plain-text report")
    rows = [[field.strip() for field in line[1:-1].split("|")]
            for line in report["text"].splitlines() if line.startswith("|") and line.endswith("|")]
    if len(rows) != 3 or any(len(row) < 2 for row in rows):
        raise ValueError("Unexpected report table")
    header, *data = rows
    by_name = {row[1]: [row[0], *row[2:]] for row in data}
    if by_name.keys() != {"New check", "Older control"}:
        raise ValueError("Unexpected report check names")
    return ({"subject": report.get("subject"), "header": header, "older": by_name["Older control"]},
            {"new": by_name["New check"]})


def worker(python, tree, work, profile, action):
    command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={work}", "-f", str(profile), str(python), "-I", "-B",
               str(HERE / "healthchecks_worker.py"), action]
    env = {"HOME": str(work), "TMPDIR": str(work), "PATH": os.defpath, "TZ": "UTC", "LC_ALL": "C"}
    with TemporaryFile(dir=work) as output, TemporaryFile(dir=work) as errors:
        process = subprocess.run(command, cwd=tree, env=env, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=errors, timeout=20, check=False)
        errors.seek(0)
        detail = errors.read(1200)
        if process.returncode or detail:
            raise ValueError(f"Healthchecks {action} failed (exit {process.returncode}): "
                             f"{detail.decode('utf-8', 'replace').strip()}")
        output.seek(0)
        raw = output.read(REPLY_LIMIT + 1)
    if len(raw) > REPLY_LIMIT:
        raise ValueError("Healthchecks output exceeded the observation limit")
    return process.returncode, raw


def replay(repo, python, work):
    parent = git(repo, work, "rev-list", "--parents", "-n", "1", REFERENCE).decode().split()
    if parent != [REFERENCE, BASELINE]:
        raise ValueError("Healthchecks source ancestry does not match the pinned pair")
    roots, digests = {}, {}
    for role, revision in (("baseline", BASELINE), ("reference", REFERENCE)):
        roots[role] = work / role
        roots[role].mkdir(mode=0o700)
        digests[role] = extract(repo, work, roots[role], revision, SOURCES)
        if digests[role] != ARCHIVES[role]:
            raise ValueError(f"Healthchecks {role} export differs from the reviewed bytes")
    profile = work / PROFILE
    raw_profile = (HERE / "fixtures" / PROFILE).read_bytes()
    if sha256(raw_profile).hexdigest() != PROFILE_SHA256:
        raise ValueError("Unexpected Healthchecks sandbox profile")
    profile.write_bytes(raw_profile)

    _, seeded = worker(python, roots["baseline"], work, profile, "seed")
    if json.loads(seeded) != {"seeded": True}:
        raise ValueError("Healthchecks seed was not created")
    seed = work / DATABASE
    shutil.copyfile(roots["baseline"] / DATABASE, seed)
    seed_bytes = seed.read_bytes()
    seed_digest = sha256(seed_bytes).hexdigest()
    before = read_sqlite(seed)
    expected = expectations(before)
    after_expected = {**before, "profile": [["monthly", "UTC", "2026-01-01"]]}
    captures, builds = {}, {}
    for role, revision in (("baseline", BASELINE), ("reference", REFERENCE)):
        tree = roots[role]
        db = tree / DATABASE
        shutil.copyfile(seed, db)
        if db.read_bytes() != seed_bytes or read_sqlite(db) != before:
            raise ValueError("Healthchecks did not start with the matching seed")

        def render(tree=tree):
            exit_code, raw = worker(python, tree, work, profile, "report")
            cli = {"transport": "local-python-cli", "exit_code": exit_code, "stdout": raw.decode("utf-8"),
                   "stdout_sha256": sha256(raw).hexdigest()}
            return AppResponse("POST", "/fixture/monthly-report", 200, cli)

        calls = asyncio.run(capture_steps({"monthly-report": render}, work))
        observed, = calls
        cli = observed["app"]["body"]
        control, outcome = observe(json.loads(cli["stdout"]))
        after = read_sqlite(db)
        if after != after_expected:
            raise ValueError("Unexpected Healthchecks state after generating the report")
        captures[role] = {"source_archive_sha256": digests[role], "before_sql": before, "after_sql": after,
                          "calls": [{"step": observed["step"], "tool": observed["tool"],
                                     "bridge_http": observed["bridge_http"], "cli": cli}]}
        builds[role] = {"commit": revision, "seed_sha256": seed_digest, "control": control, "outcome": outcome}

    if seed.read_bytes() != seed_bytes:
        raise ValueError("Pristine Healthchecks database changed")
    packet = {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": BASELINE, "reference_commit": REFERENCE,
              "seed_sha256": seed_digest, "expectations": expected, "builds": builds}
    return {"schema": "patchtrial-healthchecks-report-cli-capture/v1", "case_id": CASE_ID,
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256, "captures": captures,
            "comparison": packet, "verdict": evaluate(packet)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git-dir", type=Path, required=True, help="Local Git repo containing the pinned source")
    parser.add_argument("--app-python", type=Path, required=True, help="Trusted dedicated Healthchecks venv Python")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing private scratch directory")
    args = parser.parse_args()
    try:
        repo = args.git_dir.resolve(strict=True)
        python = args.app_python.absolute()
        if not python.is_file() or not (python.parent.parent / "pyvenv.cfg").is_file():
            raise ValueError("Expected a dedicated Healthchecks virtual environment")
        with TemporaryDirectory(prefix="patchtrial-healthchecks-", dir=args.scratch) as directory:
            evidence = replay(repo, python, Path(directory).resolve())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, sqlite3.Error) as exc:
        detail = f": {exc.__cause__}" if exc.__cause__ else ""
        print(f"Healthchecks replay stopped: {exc}{detail}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
