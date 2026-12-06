"""Capture the reviewed Kanboard #5376 task move without app HTTP or network."""
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import platform
import stat
import subprocess
import tarfile
from tempfile import TemporaryFile
from time import monotonic
from uuid import uuid4

from benchmarks import kanboard as oracle

from .benchmark_verdict import _hex, _validate_json, evaluate, loads_evidence_json
from .pr_synapse import SANDBOX, _sandbox, _wire
from .synapse_capture import kanboard_move_arguments


CASE = oracle.CASE_ID
PHP = Path("/opt/homebrew/bin/php")
LINUX_PHP = "/opt/patchtrial/kanboard/php"
SQLITE = Path("/usr/bin/sqlite3")
PHP_FIXTURE = "kanboard-5376.php"
SQL_FIXTURE = "kanboard-5376.sql"
FIXTURE_INPUTS = {name: oracle.INPUTS[name] for name in (PHP_FIXTURE, SQL_FIXTURE)}
PINS = {
    "base": (oracle.BASELINE, oracle.ARCHIVES["baseline"]),
    # This is the local PR lane Git export, not the historical corpus archive.
    "fix": (oracle.REFERENCE, "a2892fef4798cabed85ba9361145ba070ce287457acecc0d05056c71304c3fff"),
    "noop": ("4215cbf24deb953dee9874ad52a22e0ddbbf7513", "4190c106f32448ef870b30c4e590dfe80974c043046fc3b69a982bf716fbe32f"),
}
# Pin the actual exported file trees, not Git object IDs. Git substitutes
# commit-specific APP_VERSION metadata in app/constants.php even for the no-op.
SOURCE_TREES = {
    "base": "dad6b4956fb17a82bff436bdd45518696dce2de6ed574fc7c069c9fc88fba8f5",
    "fix": "421a55c7b0c860e6fc4bc05eb8fbd1289620699f05c3c5dbcc0931ef06c3f928",
    "noop": "b7b95e1235958cbcf4afa47eb9b0440f3e07b63cd5bd5f44c30fae67348c2199",
}
CAPTURE_LIMIT = 23
COMMAND_LIMIT = 7
CAPTURE_FIELDS = {"role", "commit", "archive_sha256", "source_tree_sha256", "run_id", "process_id",
                  "fixture_inputs", "seed_sha256", "php", "before_sql", "after_sql"}
SQL_ROW_TYPES = {"tasks": ({int}, {int}, {int}, {int}, {str}, {int, float}),
                 "subtasks": ({int}, {int}, {int}, {str}, {int}, {int, float}),
                 "timers": ({int}, {int}, {int}, {int}, {int}),
                 "rules": ({int}, {int}, {str}, {str}, {str}, {str})}


def _roles(candidate):
    if type(candidate) is not str or candidate not in ("fix", "noop"):
        raise ValueError("Choose the pinned upstream fix or same-tree no-op")
    return "base", candidate


def readiness_reason():
    """Check prerequisites without starting PHP or reading replay inputs."""
    if (platform.system() != "Darwin" or platform.machine() != "arm64" or
            not SANDBOX.is_file() or not os.access(SANDBOX, os.X_OK)):
        return "KANBOARD_LOCAL_RUNTIME_UNSUPPORTED"
    if not PHP.is_file() or not os.access(PHP, os.X_OK):
        return "KANBOARD_PHP_UNAVAILABLE"
    if not SQLITE.is_file() or not os.access(SQLITE, os.X_OK):
        return "KANBOARD_SQLITE_UNAVAILABLE"
    return None


def review_description(candidate):
    _roles(candidate)
    return {"case_id": CASE, "candidate": candidate, "baseline_commit": PINS["base"][0],
            "reference_commit": PINS[candidate][0], "baseline_archive_sha256": PINS["base"][1],
            "candidate_archive_sha256": PINS[candidate][1], "fixture_inputs": dict(FIXTURE_INPUTS),
            "assertions": oracle.reviewed_expectations(),
            "execution_scope": {"tool": "move_task_and_capture_estimate", "steps": ["base", candidate],
                                "operation": "Move task 1 to column 2 in each local copy and check its saved estimate.",
                                "arguments": kanboard_move_arguments()},
            "worker": {"kind": "macos-arm64-seatbelt-local", "image_id": None,
                       "schema": "patchtrial-pr-kanboard-5376/v1"}}


def _archive(path, role):
    raw = oracle.read_regular(path, oracle.ARCHIVE_BYTES)
    if len(raw) != oracle.ARCHIVE_BYTES or sha256(raw).hexdigest() != PINS[role][1]:
        raise ValueError(f"Kanboard {role} archive differs from the reviewed export")
    return raw


def _fixtures():
    raw = {}
    for name, expected in FIXTURE_INPUTS.items():
        data = oracle.read_regular(oracle.FIXTURES / name, oracle.REPLY_LIMIT)
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Kanboard fixture differs from its reviewed pin: {name}")
        raw[name] = data
    return raw


def _tree(source):
    manifest = {}
    for path in sorted(source.rglob("*")):
        mode = path.lstat().st_mode
        name = path.relative_to(source).as_posix()
        if stat.S_ISDIR(mode):
            manifest[name] = None
        elif stat.S_ISREG(mode):
            raw = oracle.read_regular(path, oracle.ARCHIVE_BYTES)
            manifest[name] = [bool(mode & stat.S_IXUSR), sha256(raw).hexdigest()]
        else:
            raise ValueError("Unexpected Kanboard source entry")
    return sha256(_wire(manifest)).hexdigest()


def _checkpoint(stop, deadline):
    if stop is not None and stop.is_set():
        raise RuntimeError("The replay was cancelled")
    if monotonic() >= deadline:
        raise RuntimeError("Kanboard capture exceeded its total time limit")


def _command(argv, cwd, scratch, stop, deadline, *, label, stdin=None, extra=None, isolated=None):
    _checkpoint(stop, deadline)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch),
           "LC_ALL": "C", "TZ": "UTC", **(extra or {})}
    command = isolated if isolated is not None else nullcontext([*_sandbox(scratch), *argv])
    with command as launched, TemporaryFile(dir=scratch) as output, TemporaryFile(dir=scratch) as errors, subprocess.Popen(
        launched, cwd=cwd, env=env if isolated is None else None, stdout=output, stderr=errors,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
    ) as child:
        try:
            child.communicate(stdin, timeout=min(COMMAND_LIMIT, max(0, deadline - monotonic())))
        except subprocess.TimeoutExpired as exc:
            child.kill()
            child.wait()
            raise RuntimeError(f"{label} exceeded its time limit") from exc
        errors.seek(0)
        detail = errors.read(1_200)
        if child.returncode or detail:
            raise RuntimeError(f"{label} failed (exit {child.returncode}): {detail.decode('utf-8', 'replace').strip()}")
        output.seek(0)
        raw = output.read(oracle.REPLY_LIMIT + 1)
    _checkpoint(stop, deadline)
    if not 0 < len(raw) <= oracle.REPLY_LIMIT:
        raise ValueError(f"Invalid {label} output size")
    return child.pid, raw.decode("utf-8")


def _php(source, scratch, stop, deadline, operation, worker):
    args = ["-n", "-d", "display_errors=stderr", "-d", "log_errors=0", "-d", "ffi.enable=false"]
    fixture = oracle.FIXTURES / PHP_FIXTURE
    isolated = None
    if worker is not None:
        from .pr_linux_worker import Mount

        isolated = worker.command([LINUX_PHP, *args, f"/support/{PHP_FIXTURE}", operation], cwd="/source", timeout=6,
            mounts=(Mount(source, "/source"), Mount(fixture, f"/support/{PHP_FIXTURE}"), Mount(scratch, "/data", True)),
            environment={"DATA_DIR": "/data", "LOG_DRIVER": "file"})
    return _command([str(PHP), *args, str(fixture), operation], source, scratch, stop, deadline,
                    label=f"Kanboard {operation}", extra={"DATA_DIR": str(scratch), "LOG_DRIVER": "file"}, isolated=isolated)


def _readback(db, scratch, stop, deadline, sql, worker):
    scratch.mkdir(mode=0o700)
    before = oracle._db_bytes(db)
    args = [str(SQLITE), "-batch", "-bail", "-readonly", "-init"]
    isolated = None
    if worker is not None:
        from .pr_linux_worker import Mount

        isolated = worker.command([*args, f"/support/{SQL_FIXTURE}", "/fixture/db.sqlite"], cwd="/fixture", timeout=6,
            mounts=(Mount(db, "/fixture/db.sqlite"), Mount(oracle.FIXTURES / SQL_FIXTURE, f"/support/{SQL_FIXTURE}")))
    _, raw = _command([*args, "/dev/null", str(db)], scratch, scratch, stop, deadline,
                      label="Kanboard SQLite readback", stdin=sql if worker is None else None, isolated=isolated)
    if oracle._db_bytes(db) != before:
        raise ValueError("Read-only Kanboard query changed its fixture")
    return {"raw": raw, "state": loads_evidence_json(raw.encode("utf-8"))}


def capture_pair(inputs: Path, runtime: Path, candidate: str, *, stop=None, worker=None) -> list:
    """Inside the matched tool callback, run only one stock move for each export."""
    roles = _roles(candidate)
    deadline = monotonic() + (48 if worker is not None else CAPTURE_LIMIT)
    _checkpoint(stop, deadline)
    if reason := (readiness_reason() if worker is None else worker.readiness_reason()):
        raise RuntimeError(reason)
    runtime = runtime.resolve(strict=True)
    paths = {role: inputs / CASE / f"source-{role}.tar" for role in roles}
    fixtures = _fixtures()
    sources, digests = {}, {}
    for role in roles:
        _checkpoint(stop, deadline)
        archive = _archive(paths[role], role)
        source = runtime / role / "source"
        source.parent.mkdir(mode=0o700)
        source.mkdir(mode=0o700)
        with tarfile.open(fileobj=BytesIO(archive), mode="r:") as tar:
            members = tar.getmembers()
            if not members or any(not (entry.isfile() or entry.isdir()) for entry in members):
                raise ValueError("Invalid reviewed Kanboard source archive")
            tar.extractall(source, members=members, filter="data")
        sources[role], digests[role] = source, _tree(source)
        if digests[role] != SOURCE_TREES[role]:
            raise ValueError("The extracted Kanboard source differs from its reviewed tree")

    # One seed operation, then independent byte-identical private copies for both moves.
    seed_dir = runtime / "seed"
    seed_dir.mkdir(mode=0o700)
    _, seed_raw = _php(sources["base"], seed_dir, stop, deadline, "seed", worker)
    if _wire(loads_evidence_json(seed_raw.encode("utf-8"))) != b'{"seeded":true}':
        raise ValueError("Invalid Kanboard seed reply")
    seed_db = seed_dir / "db.sqlite"
    seed = oracle._db_bytes(seed_db)
    seed_sha256 = sha256(seed).hexdigest()
    captures = []
    for role in roles:
        _checkpoint(stop, deadline)
        root = sources[role].parent
        scratch = root / "data"
        scratch.mkdir(mode=0o700)
        db = scratch / "db.sqlite"
        with db.open("xb") as stream:
            stream.write(seed)
        before = _readback(db, root / "sql-before", stop, deadline, fixtures[SQL_FIXTURE], worker)
        if oracle._db_bytes(db) != seed or _wire(before["state"]) != _wire(oracle.reviewed_seed()):
            raise ValueError("Kanboard build did not start from the reviewed seed copy")
        pid, php = _php(sources[role], scratch, stop, deadline, "move", worker)
        after = _readback(db, root / "sql-after", stop, deadline, fixtures[SQL_FIXTURE], worker)
        captures.append({"role": role, "commit": PINS[role][0], "archive_sha256": PINS[role][1],
                         "source_tree_sha256": digests[role], "run_id": uuid4().hex, "process_id": pid,
                         "fixture_inputs": dict(FIXTURE_INPUTS), "seed_sha256": seed_sha256,
                         "php": {"transport": "local-php-cli" if worker is None else "rootless-podman-php-cli",
                                 "exit_code": 0, "stdout": php,
                                 "stdout_sha256": sha256(php.encode("utf-8")).hexdigest()},
                         "before_sql": before, "after_sql": after})

    _fixtures()
    for role in roles:
        _archive(paths[role], role)
        if _tree(sources[role]) != digests[role]:
            raise ValueError("The Kanboard source tree changed during the replay")
    if oracle._db_bytes(seed_db) != seed:
        raise ValueError("The Kanboard seed changed during the replay")
    _checkpoint(stop, deadline)
    return captures


def _decode_reply(raw):
    if type(raw) is not str or not 0 < len(raw) <= oracle.REPLY_LIMIT:
        raise ValueError("Missing or oversized Kanboard output")
    try:
        data = raw.encode("utf-8")
        if len(data) > oracle.REPLY_LIMIT:
            raise ValueError("Oversized Kanboard output")
        parsed = loads_evidence_json(data)
        _validate_json(parsed)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Malformed Kanboard output") from exc
    return data, parsed


def _sql_state(observation):
    if type(observation) is not dict or observation.keys() != {"raw", "state"}:
        raise ValueError("Missing actual Kanboard SQLite readback")
    _, state = _decode_reply(observation["raw"])
    if type(state) is not dict or state.keys() != oracle.STATE_KEYS or type(state["integrity"]) is not str:
        raise ValueError("Malformed Kanboard SQLite observation")
    for key, layout in SQL_ROW_TYPES.items():
        rows = state[key]
        if type(rows) is not list or any(
            type(row) is not list or len(row) != len(layout) or
            any(type(cell) not in kinds for cell, kinds in zip(row, layout, strict=True)) for row in rows
        ):
            raise ValueError("Malformed Kanboard SQLite row")
    _validate_json(observation["state"])
    if _wire(observation["state"]) != _wire(state):
        raise ValueError("Parsed Kanboard SQLite state differs from raw output")
    return state


def _php_stdout(observation, *, linux=False):
    transport = "rootless-podman-php-cli" if linux else "local-php-cli"
    if (type(observation) is not dict or observation.keys() != {"transport", "exit_code", "stdout", "stdout_sha256"} or
            observation["transport"] != transport or type(observation["exit_code"]) is not int or
            observation["exit_code"] != 0):
        raise ValueError("Missing actual Kanboard PHP reply")
    data, _ = _decode_reply(observation["stdout"])
    if sha256(data).hexdigest() != observation["stdout_sha256"]:
        raise ValueError("Kanboard PHP reply differs from its recorded digest")
    return observation["stdout"]


def compare_captures(candidate: str, captures: list, *, linux=False) -> tuple[dict, dict]:
    """Recompute from PHP stdout and independent SQLite output, never execute the app."""
    roles = _roles(candidate)
    if type(captures) is not list or len(captures) != 2:
        raise ValueError("Two independent Kanboard app captures are required")
    seeds, moves = [], []
    reviewed_seed = _wire(oracle.reviewed_seed())
    for role, capture in zip(roles, captures, strict=True):
        if (type(capture) is not dict or capture.keys() != CAPTURE_FIELDS or capture["role"] != role or
                (capture["commit"], capture["archive_sha256"]) != PINS[role] or
                type(capture["fixture_inputs"]) is not dict or capture["fixture_inputs"] != FIXTURE_INPUTS or
                type(capture["process_id"]) is not int or capture["process_id"] <= 0 or
                not _hex(capture["run_id"], 32) or capture["source_tree_sha256"] != SOURCE_TREES[role] or
                not _hex(capture["seed_sha256"], 64)):
            raise ValueError("Kanboard capture provenance did not match the reviewed inputs")
        seed = _sql_state(capture["before_sql"])
        if _wire(seed) != reviewed_seed:
            raise ValueError("Unexpected Kanboard seed")
        seeds.append(seed)
        moves.append((_php_stdout(capture["php"], linux=linux), _sql_state(capture["after_sql"])))
    base, reference = captures
    if base["run_id"] == reference["run_id"] or base["process_id"] == reference["process_id"]:
        raise ValueError("The Kanboard moves were not independent")
    if base["seed_sha256"] != reference["seed_sha256"]:
        raise ValueError("The Kanboard moves did not start from the same seed bytes")
    packet = oracle.comparison(base["seed_sha256"], seeds[0], *moves)
    # The historical oracle has a fixed official reference revision. Bind the
    # freshly recomputed comparison to the actual pinned candidate instead.
    packet["reference_commit"] = packet["builds"]["reference"]["commit"] = reference["commit"]
    return evaluate(packet), packet
