"""Replay the pinned FreshRSS #9551 OPML import through local Synapse."""
import argparse
import asyncio
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile

from patchtrial.benchmark_verdict import SCHEMA, evaluate

from .freshrss_app import DB


CASE_ID = "freshrss-9551"
BASELINE = "8e281292f98ccbb6b8a3fab4d798b12145f3277d"
REFERENCE = "02aaa56aca7972c6d5a1ab1b81543cb415217fbe"
ARCHIVE_BYTES = 9_349_120
ARCHIVES = {
    "baseline": "f18a3ab302bfb3c50882e27124c9a96fda2d26ddcf69b7848ada4299f4172d2f",
    "reference": "a99fd38fb067be13c29bf98381cf31a0f1d6f3ef0b316d188485bdc661fc9917",
}
FIXTURES = Path(__file__).resolve().parent / "fixtures"
OPML = "freshrss-9551.opml"
SQL = "freshrss-9551.sql"
PROFILE = "kanboard-5376-offline.sb"
INPUTS = {
    OPML: "3a9f872e9e55746b41970086113d017f6f76427f6bf9c995d99bf6a57bb5daf0",
    SQL: "cb4e1be7dba221c6d875fbb3d52216c58b970582b22edb64ef0da0e54970377d",
    PROFILE: "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846",
}
LIMIT = 8192
DEFAULT = "Uncategorized"
NEWS = ["News", "https://example.test/news.xml"]
SEED = {"integrity": "ok", "categories": [DEFAULT], "feeds": [], "entries": 0}


def _read_file(path, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_size > limit:
            raise ValueError(f"Expected a bounded regular file: {path.name}")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"File exceeds the read limit: {path.name}")
    return data


def extract_archive(path, destination, role):
    raw = _read_file(path, ARCHIVE_BYTES)
    digest = sha256(raw).hexdigest()
    if len(raw) != ARCHIVE_BYTES or digest != ARCHIVES[role]:
        raise ValueError(f"FreshRSS {role} archive differs from the reviewed export")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        destination.mkdir(mode=0o700)
        archive.extractall(destination, filter="data")
    return digest


def _observations(state):
    if (type(state) is not dict or state.keys() != SEED.keys()
            or type(state["categories"]) is not list or type(state["feeds"]) is not list
            or any(type(row) is not list or len(row) != 2 for row in state["feeds"])):
        raise ValueError("Unexpected FreshRSS SQLite observation")
    categories, feeds = state["categories"], state["feeds"]
    control = {
        "integrity": state["integrity"],
        "entries": state["entries"],
        "categories": [name for name in categories if name in ("News", DEFAULT)],
        "feeds": [row for row in feeds if row[1] == NEWS[1]],
    }
    outcome = {
        "categories": [name for name in categories if name not in ("News", DEFAULT)],
        "feeds": [row for row in feeds if row[1] != NEWS[1]],
    }
    return control, outcome


def comparison(seed_sha256, seed, baseline, reference):
    if json.dumps(seed, sort_keys=True) != json.dumps(SEED, sort_keys=True):
        raise ValueError("Unexpected FreshRSS seed")
    expected = {
        "control": {"integrity": "ok", "entries": 0, "categories": ["News", DEFAULT], "feeds": [NEWS]},
        "baseline": {"categories": [], "feeds": []},
        "fixed": {"categories": ["42", "90"],
                  "feeds": [["42", "https://example.test/42.xml"], ["90", "https://example.test/90.xml"]]},
    }
    builds = {}
    for role, revision, state in (("baseline", BASELINE, baseline), ("reference", REFERENCE, reference)):
        control, outcome = _observations(state)
        builds[role] = {"commit": revision, "seed_sha256": seed_sha256, "control": control, "outcome": outcome}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": BASELINE, "reference_commit": REFERENCE,
            "seed_sha256": seed_sha256, "expectations": expected, "builds": builds}


def _run(command, work, *, env, label, stdin=None, expected_stderr=b""):
    with TemporaryFile(dir=work) as output, TemporaryFile(dir=work) as errors:
        process = subprocess.run(command, cwd=work, env=env, input=stdin,
                                 stdin=subprocess.DEVNULL if stdin is None else None,
                                 stdout=output, stderr=errors, timeout=15, check=False)
        errors.seek(0)
        detail = errors.read(1200)
        if process.returncode or detail != expected_stderr:
            raise ValueError(f"{label} failed (exit {process.returncode}): {detail.decode('utf-8', 'replace').strip()}")
        output.seek(0)
        raw = output.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError(f"{label} exceeded the observation size limit")
    return process.returncode, raw


def _db_bytes(path):
    if (path.stat(follow_symlinks=False).st_nlink != 1
            or any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("Expected a standalone FreshRSS fixture database")
    return _read_file(path, 1_048_576)


def _readback(db, work, env, sql):
    before = _db_bytes(db)
    _, raw = _run(["/usr/bin/sqlite3", "-batch", "-bail", "-readonly", "-init", "/dev/null", str(db)],
                  work, env=env, label="Independent SQLite readback", stdin=sql)
    if _db_bytes(db) != before:
        raise ValueError("Read-only SQLite query changed the FreshRSS fixture")
    text = raw.decode("utf-8")
    return {"raw": text, "state": json.loads(text)}


def replay(archives, php, work):
    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    digests = {role: extract_archive(archives / f"{role}.tar", work / role, role) for role in ARCHIVES}
    inputs = {name: _read_file(FIXTURES / name, LIMIT) for name in INPUTS}
    for name, raw in inputs.items():
        if sha256(raw).hexdigest() != INPUTS[name]:
            raise ValueError(f"FreshRSS input differs from the reviewed fixture: {name}")
    opml = work / OPML
    opml.write_bytes(inputs[OPML])
    profile = work / "offline.sb"
    profile.write_bytes(inputs[PROFILE])
    for name in ("home", "sessions"):
        (work / name).mkdir(mode=0o700)
    env = {"HOME": str(work / "home"), "TMPDIR": str(work), "PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}
    php_command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={work}", "-f", str(profile),
                   "/usr/bin/arch", "-arm64", str(php), "-n", "-d", "display_errors=stderr",
                   "-d", "ffi.enable=false", "-d", f"session.save_path={work / 'sessions'}"]

    def php_step(role, data, script, *flags, expected_stderr=b""):
        return _run([*php_command, str(work / role / "cli" / script), *flags], work,
                    env={**env, "DATA_PATH": str(data)}, label=f"FreshRSS {role} {script}",
                    expected_stderr=expected_stderr)

    seed = work / "seed"
    shutil.copytree(work / "baseline" / "data", seed)
    php_step("baseline", seed, "do-install.php", "--default-user=fixture", "--db-type=sqlite",
             "--auth-type=form", "--allow-anonymous=false", "--allow-anonymous-refresh=false",
             "--disable-update=true", "--api-enabled=false", expected_stderr="FreshRSS install…\n".encode())
    php_step("baseline", seed, "create-user.php", "--user=fixture", "--no-default-feeds")
    seed_bytes = _db_bytes(seed / DB)
    before = _readback(seed / DB, work, env, inputs[SQL])
    if json.dumps(before["state"], sort_keys=True) != json.dumps(SEED, sort_keys=True):
        raise ValueError("Unexpected FreshRSS seed")

    captures, observations = {}, {}
    for role in ARCHIVES:
        data = work / f"{role}-data"
        shutil.copytree(seed, data)
        db = data / DB
        start = _readback(db, work, env, inputs[SQL])
        if _db_bytes(db) != seed_bytes or start != before:
            raise ValueError("FreshRSS build did not start from the same SQLite seed")

        def import_opml(role=role, data=data):
            status, raw = php_step(role, data, "import-for-user.php", "--user=fixture", f"--filename={opml}")
            cli = {"transport": "local-php-cli", "exit_code": status, "stdout": raw.decode("utf-8"),
                   "stdout_sha256": sha256(raw).hexdigest()}
            # AppResponse is the bridge envelope. The public capture retains the actual CLI result.
            return AppResponse("POST", "/fixture/import-opml", 200, cli)

        observed_calls = asyncio.run(capture_steps({"import-opml": import_opml}, work))
        calls = [{"step": call["step"], "tool": call["tool"], "bridge_http": call["bridge_http"],
                  "cli": call["app"]["body"]} for call in observed_calls]
        after = _readback(db, work, env, inputs[SQL])
        observations[role] = after["state"]
        captures[role] = {"source_archive_sha256": digests[role], "before_sql": start, "after_sql": after,
                          "calls": calls}

    if _db_bytes(seed / DB) != seed_bytes or _read_file(opml, LIMIT) != inputs[OPML]:
        raise ValueError("FreshRSS seed or OPML changed during replay")
    packet = comparison(sha256(seed_bytes).hexdigest(), before["state"], **observations)
    return {"schema": "patchtrial-freshrss-opml-cli-capture/v1", "case_id": CASE_ID, "fixture_inputs": INPUTS,
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True, help="Directory containing both reviewed exports")
    parser.add_argument("--php", type=Path, required=True, help="Trusted native PHP CLI with XML and PDO SQLite")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing private scratch directory")
    args = parser.parse_args(argv)
    try:
        archives, php, scratch = (path.resolve(strict=True) for path in (args.archive_dir, args.php, args.scratch))
        if not archives.is_dir() or not scratch.is_dir() or not php.is_file() or not os.access(php, os.X_OK):
            raise ValueError("Expected reviewed archives, a trusted PHP executable and private scratch")
        with TemporaryDirectory(prefix="patchtrial-freshrss-opml-", dir=scratch) as folder:
            evidence = replay(archives, php, Path(folder))
    except KeyboardInterrupt:
        print("FreshRSS OPML replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        cause = f": {exc.__cause__}" if exc.__cause__ is not None else ""
        print(f"FreshRSS OPML replay stopped: {exc}{cause}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
