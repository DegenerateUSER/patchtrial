"""Replay the pinned Kanboard #5376 task move through the local Synapse bridge."""
import argparse
import asyncio
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile

from patchtrial.benchmark_verdict import SCHEMA, evaluate


CASE_ID = "kanboard-5376"
CAPTURE_SCHEMA = "patchtrial-kanboard-cli-capture/v1"
TYPED_CAPTURE_SCHEMA = "patchtrial-kanboard-cli-capture/v2"
MOVE_STEP = "move-task"
BASELINE = "86a7fff9d484f65f1620888ae51da7b27a168b03"
REFERENCE = "63bd9f1bb6e9b460e189592c80f014d5ea772217"
STATE_KEYS = {"integrity", "tasks", "subtasks", "timers", "rules"}
TRIGGER = "\\Kanboard\\Action\\SubtaskTimerMoveTaskColumn"
ARCHIVE_BYTES = 11_530_240
ARCHIVES = {
    "baseline": "8bbc99e071ef25a62134efcb782a8c1e857bf42a0d277fd08037208911247e50",
    "reference": "26c5036fdbd42d8498533169d264ffcec6b715a0ef3573a259f97adfbe485885",
}
FIXTURES = Path(__file__).resolve().parent / "fixtures"
INPUTS = {
    "kanboard-5376.php": "610c5e39545ac3fce1f58a79f452e037468dee6fff1b8615fc0b90186cd1ddd4",
    "kanboard-5376.sql": "4671ea232e49ac93225f44d5eb54fc9921cca687a909e44abdf37d11b8c895e2",
    "kanboard-5376-offline.sb": "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846",
}
DB_LIMIT = 4 * 1024 * 1024
REPLY_LIMIT = 8192


def read_regular(path, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        size = os.fstat(stream.fileno())
        if not stat.S_ISREG(size.st_mode) or size.st_size > limit:
            raise ValueError("Expected a bounded regular Kanboard input")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Kanboard input exceeds the size limit")
    return data


def extract_reviewed_archive(archive, dest, role):
    """Open exactly the bytes checked against the role-specific Git export pin."""
    expected = ARCHIVES[role]
    raw = read_regular(archive, ARCHIVE_BYTES)
    if len(raw) != ARCHIVE_BYTES or sha256(raw).hexdigest() != expected:
        raise ValueError(f"Kanboard {role} archive differs from the reviewed export")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as tar:
        dest.mkdir(mode=0o700)
        tar.extractall(dest, filter="data")
    return expected


def _coded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in Kanboard observation")
    return result


def _observe(record):
    raw, database = record
    app = json.loads(raw, object_pairs_hook=_object)
    if (type(database) is not dict or database.keys() != STATE_KEYS or
            any(type(database[key]) is not list for key in ("tasks", "subtasks", "timers", "rules")) or
            len(database["tasks"]) != 2 or
            any(type(row) is not list or len(row) != 6 for row in database["tasks"])):
        raise ValueError("Unexpected Kanboard SQLite observation")
    task, control = database["tasks"]
    expected_reply = {"moved": True, "task_id": task[0], "column_id": task[2], "time_estimated": task[5]}
    if _coded(app) != _coded(expected_reply):
        raise ValueError("Kanboard PHP readback disagrees with the SQLite observation")
    return ({"integrity": database["integrity"], "unrelated_task": control, "rules": database["rules"]},
            {"moved_task": task, "subtasks": database["subtasks"], "timers": database["timers"]})


def reviewed_seed():
    return {
        "integrity": "ok", "tasks": [[1, 1, 1, 1, "Track migration", 5], [2, 1, 1, 1, "Unrelated estimate", 9]],
        "subtasks": [], "timers": [],
        "rules": [[1, 1, "task.move.column", TRIGGER, "column_id", "2"],
                  [1, 1, "task.move.column", TRIGGER, "subtask", "Automatic timer"]],
    }


def reviewed_expectations():
    seed = reviewed_seed()
    first, control = seed["tasks"]
    moved = [first[0], first[1], 2, first[3], first[4], first[5]]
    subtasks = [[1, 1, 1, "Automatic timer", 1, 0]]
    timers = [[1, 1, 1, 1, 1]]
    return {
        "control": {"integrity": seed["integrity"], "unrelated_task": control, "rules": seed["rules"]},
        "baseline": {"moved_task": [*moved[:-1], 0], "subtasks": subtasks, "timers": timers},
        "fixed": {"moved_task": moved, "subtasks": subtasks, "timers": timers},
    }


def comparison(seed_sha256, seed, baseline, reference):
    """Bind original seed, PHP reply, separate SQLite readback, and expectations."""
    if _coded(seed) != _coded(reviewed_seed()):
        raise ValueError("Unexpected Kanboard seed")
    builds = {}
    for role, revision, record in (("baseline", BASELINE, baseline), ("reference", REFERENCE, reference)):
        control, outcome = _observe(record)
        builds[role] = {"commit": revision, "seed_sha256": seed_sha256, "control": control, "outcome": outcome}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": BASELINE, "reference_commit": REFERENCE,
            "seed_sha256": seed_sha256, "expectations": reviewed_expectations(), "builds": builds}


def _run(command, work, *, cwd, label, stdin=None, **extra_env):
    env = {"PATH": os.defpath, "HOME": str(work), "TMPDIR": str(work), "LC_ALL": "C", "TZ": "UTC", **extra_env}
    with TemporaryFile(dir=work) as output, TemporaryFile(dir=work) as errors:
        process = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL if stdin is None else None,
                                 input=stdin, stdout=output, stderr=errors, timeout=10, check=False)
        errors.seek(0)
        detail = errors.read(1200)
        if process.returncode or detail:
            raise ValueError(f"{label} failed (exit {process.returncode}): {detail.decode('utf-8', 'replace').strip()}")
        output.seek(0)
        raw = output.read(REPLY_LIMIT + 1)
    if len(raw) > REPLY_LIMIT:
        raise ValueError(f"{label} exceeded the observation size limit")
    return raw.decode("utf-8")


def _db_bytes(path):
    if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("Unexpected sidecar for the Kanboard fixture")
    return read_regular(path, DB_LIMIT)


def _readback(db, work, sql):
    before = _db_bytes(db)
    raw = _run(["/usr/bin/sqlite3", "-batch", "-bail", "-readonly", "-init", "/dev/null", str(db)],
               work, cwd=work, label="Independent SQLite readback", stdin=sql)
    if _db_bytes(db) != before:
        raise ValueError("Read-only Kanboard query changed its fixture")
    return {"raw": raw, "state": json.loads(raw, object_pairs_hook=_object)}


def replay(archives, php, work, *, sealed_guest=False, typed_tool=False):
    """Run one fixed operation on each role, with identical initial DB bytes."""
    digests = {role: extract_reviewed_archive(archives / f"{role}.tar", work / role, role) for role in ARCHIVES}
    for filename, expected in INPUTS.items():
        data = read_regular(FIXTURES / filename, REPLY_LIMIT)
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Kanboard input differs from the reviewed fixture: {filename}")
        (work / filename).write_bytes(data)
    sql = read_regular(work / "kanboard-5376.sql", REPLY_LIMIT)

    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_kanboard_move, capture_steps

    provenance = {"schema": CAPTURE_SCHEMA, "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256}
    if typed_tool:
        from patchtrial.kanboard_tool_pin import tool_provenance
        provenance.update(schema=TYPED_CAPTURE_SCHEMA, **tool_provenance())

    php_command = [str(php)] if sealed_guest else [
        "/usr/bin/sandbox-exec", "-D", f"SCRATCH={work}", "-f", str(work / "kanboard-5376-offline.sb"),
        "/usr/bin/arch", "-arm64", str(php), "-n",
    ]
    php_command += ["-d", "display_errors=stderr", "-d", "log_errors=0", "-d", "ffi.enable=false",
                    str(work / "kanboard-5376.php")]

    def run_php(role, data, operation):
        return _run([*php_command, operation], work, cwd=work / role, label=f"Kanboard {role} {operation}",
                    DATA_DIR=str(data), LOG_DRIVER="file")

    seed_data = work / "seed-data"
    seed_data.mkdir()
    if json.loads(run_php("baseline", seed_data, "seed"), object_pairs_hook=_object) != {"seeded": True}:
        raise ValueError("Invalid Kanboard seed reply")
    seed_db = seed_data / "db.sqlite"
    seed_bytes = _db_bytes(seed_db)
    seed = _readback(seed_db, work, sql)
    captures, observations = {}, {}

    for role in ARCHIVES:
        data = work / f"{role}-data"
        data.mkdir()
        db = data / "db.sqlite"
        db.write_bytes(seed_bytes)
        before = _readback(db, work, sql)
        if _db_bytes(db) != seed_bytes or before != seed:
            raise ValueError("Kanboard build did not start from the pinned fixture copy")

        def move(role=role, data=data):
            raw = run_php(role, data, "move")
            # This is a bridge envelope around local PHP stdout, not Kanboard HTTP.
            body = {
                "transport": "local-php-cli", "exit_code": 0, "raw": raw,
                "sha256": sha256(raw.encode("utf-8")).hexdigest(),
            }
            if typed_tool:
                body["output"] = json.loads(raw, object_pairs_hook=_object)
            return AppResponse("POST", "/fixture/move-task", 200, body)

        observed_calls = ([asyncio.run(capture_kanboard_move(move, work))] if typed_tool else
                          asyncio.run(capture_steps({MOVE_STEP: move}, work)))
        calls = []
        for observed in observed_calls:
            body = observed["app"]["body"]
            calls.append({
                "step": observed["step"], "tool": observed["tool"], "bridge_http": observed["bridge_http"],
                "cli": {"transport": body["transport"], "exit_code": body["exit_code"],
                        "stdout": body["raw"], "stdout_sha256": body["sha256"]},
            })
            if typed_tool:
                calls[-1].update(arguments=observed["arguments"], duration_ms=observed["duration_ms"],
                                 output=body["output"])
        after = _readback(db, work, sql)
        observations[role] = (calls[0]["cli"]["stdout"], after["state"])
        captures[role] = {"source_archive_sha256": digests[role], "before_sql": before,
                          "after_sql": after, "calls": calls}

    if _db_bytes(seed_db) != seed_bytes:
        raise ValueError("Kanboard source seed changed during replay")
    packet = comparison(sha256(seed_bytes).hexdigest(), seed["state"], **observations)
    return {"case_id": CASE_ID, "fixture_inputs": INPUTS, **provenance,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True, help="Directory containing both reviewed exports")
    parser.add_argument("--php", type=Path, required=True, help="Trusted native PHP CLI with PDO SQLite")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing private scratch directory")
    args = parser.parse_args(argv)
    try:
        archives, php, scratch = (path.resolve(strict=True) for path in (args.archive_dir, args.php, args.scratch))
        if not archives.is_dir() or not scratch.is_dir() or not php.is_file() or not os.access(php, os.X_OK):
            raise ValueError("Expected reviewed archives, a trusted PHP executable and private scratch")
        with TemporaryDirectory(prefix="patchtrial-kanboard-", dir=scratch) as work:
            evidence = replay(archives, php, Path(work))
    except KeyboardInterrupt:
        print("Kanboard replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        detail = f": {exc.__cause__}" if exc.__cause__ is not None else ""
        print(f"Kanboard replay stopped: {exc}{detail}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
