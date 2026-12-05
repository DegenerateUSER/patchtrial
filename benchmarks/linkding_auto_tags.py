"""Replay the reviewed Linkding #815 bookmark preview on disposable databases."""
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
from urllib.parse import urlencode

from patchtrial.benchmark_verdict import SCHEMA, evaluate


HERE = Path(__file__).resolve().parent
CASE_ID = "linkding-815"
BASELINE = "cb0301fd9e55bc5bb4eb50ae3800a9a5d0168145"
REFERENCE = "7572aa5bc969554c4a057d9225f85a6c613283c7"
ARCHIVES = {
    "baseline": "b015849054a157daf19175e33b1d0e188bc0879074866bdf92b8342bad163d2b",
    "reference": "69df1613fa1bfaca17a91b5a9a33f5f6f9322efb36651b2ae27ec7f840be1871",
}
ARCHIVE_BYTES = 1_536_000
REPLY_LIMIT = 8192
DB_LIMIT = 4 * 1024 * 1024
DB = Path("data/db.sqlite3")
WORKER = "linkding_auto_tags_worker.py"
PROFILE = "kanboard-5376-offline.sb"
INPUT = "linkding-815.json"
SQL = "linkding-815.sql"
INPUTS = {
    WORKER: "72ed3560bdfd7fa8923942162ea42d2538cf6f749d74e5a9b9add66968669304",
    PROFILE: "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846",
    INPUT: "8d729b3ec0470ddd389582ca5e52f288210dc37e22f5be3bfcd350203c75e4a9",
    SQL: "f1142ee4ac6b9531d678e54ffdeb76d6918246bfaeb51398e1fac8df45e528eb",
}
STEPS = ("with-port", "without-port", "other-host")
URLS = ("https://example.test:8080/", "https://example.test/", "https://other.test/")
SEED = {
    "integrity": "ok",
    "bookmarks": [[i, 1, url, "Saved fixture", 0] for i, url in enumerate(URLS, 1)],
    "profile_rules": [[1, "example.test demo"]],
    "tag_count": 0,
}


def _read(path, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError(f"Expected a bounded regular file: {path.name}")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"Read limit exceeded: {path.name}")
    return raw


def extract_archive(path, destination, role):
    raw = _read(path, ARCHIVE_BYTES)
    digest = sha256(raw).hexdigest()
    if len(raw) != ARCHIVE_BYTES or digest != ARCHIVES[role]:
        raise ValueError(f"Expected the reviewed Linkding {role} archive")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        destination.mkdir(mode=0o700)
        archive.extractall(destination, filter="data")
    return digest


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate key in Linkding observation")
    return data


def _json(raw):
    return json.loads(raw, object_pairs_hook=_object)


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _path(url):
    return "/api/bookmarks/check/?" + urlencode({"url": url})


def _preview(status, body):
    if status != 200:
        return {"status": status, "error": body}
    try:
        row = body["bookmark"]
        meta = body["metadata"]
        return {"status": status, "bookmark": [row[key] for key in ("id", "url", "website_title", "tag_names")],
                "metadata": [meta["url"], meta["title"]], "auto_tags": body["auto_tags"]}
    except (KeyError, TypeError) as exc:
        raise ValueError("Incomplete successful Linkding preview") from exc


def _observe(calls):
    if type(calls) is not list or len(calls) != len(STEPS):
        raise ValueError("Expected exactly three Linkding preview steps")
    results = {}
    for step, url, call in zip(STEPS, URLS, calls, strict=True):
        if (type(call) is not dict or call.keys() != {"step", "tool", "bridge_http", "app"}
                or call["step"] != step or call["tool"] != "run_benchmark_step"
                or type(call["bridge_http"]) is not int or call["bridge_http"] != 200):
            raise ValueError("Unexpected Linkding preview call")
        app = call["app"]
        if (type(app) is not dict or app.keys() != {"method", "path", "status", "body"}
                or app["method"] != "GET" or app["path"] != _path(url)
                or type(app["status"]) is not int or not 200 <= app["status"] <= 599
                or type(app["body"]) is not dict):
            raise ValueError("Invalid Linkding preview observation")
        results[step] = _preview(app["status"], app["body"])
    return {step: results[step] for step in STEPS[1:]}, {STEPS[0]: results[STEPS[0]]}


def comparison(seed_sha256, seed, baseline, reference):
    if _canonical(seed) != _canonical(SEED):
        raise ValueError("Unexpected Linkding preview seed")
    expected = {}
    for step, (ident, _, url, title, _) in zip(STEPS, seed["bookmarks"], strict=True):
        expected[step] = {"status": 200, "bookmark": [ident, url, title, []], "metadata": [url, title],
                          "auto_tags": ["demo"] if url in URLS[:2] else []}
    checks = {
        "control": {step: expected[step] for step in STEPS[1:]},
        "baseline": {STEPS[0]: {"status": 500, "error": {"error_type": "InvalidCodepoint"}}},
        "fixed": {STEPS[0]: expected[STEPS[0]]},
    }
    builds = {}
    for role, commit, calls in (("baseline", BASELINE, baseline), ("reference", REFERENCE, reference)):
        control, outcome = _observe(calls)
        builds[role] = {"commit": commit, "seed_sha256": seed_sha256, "control": control, "outcome": outcome}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": BASELINE, "reference_commit": REFERENCE,
            "seed_sha256": seed_sha256, "expectations": checks, "builds": builds}


def _run(command, work, tree, label, *, stdin=None, timeout=8):
    env = {"HOME": str(work / "home"), "TMPDIR": str(work / "tmp"), "PATH": "/usr/bin:/bin",
           "LC_ALL": "C", "TZ": "UTC"}
    with TemporaryFile(dir=work) as stdout, TemporaryFile(dir=work) as stderr:
        result = subprocess.run(command, cwd=tree, env=env, input=stdin,
                                stdin=subprocess.DEVNULL if stdin is None else None,
                                stdout=stdout, stderr=stderr, timeout=timeout, check=False)
        stderr.seek(0)
        detail = stderr.read(1200)
        if result.returncode or detail:
            raise ValueError(f"{label} failed (exit {result.returncode}): {detail.decode('utf-8', 'replace').strip()}")
        stdout.seek(0)
        raw = stdout.read(REPLY_LIMIT + 1)
    if not raw or len(raw) > REPLY_LIMIT:
        raise ValueError(f"{label} returned an empty or oversized observation")
    return raw


def _db_bytes(path):
    if (path.stat(follow_symlinks=False).st_nlink != 1
            or any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("Expected a standalone Linkding fixture database")
    return _read(path, DB_LIMIT)


def _readback(path, work, sql):
    before = _db_bytes(path)
    raw = _run(["/usr/bin/sqlite3", "-init", "/dev/null", "-batch", "-bail", "-readonly", str(path)],
               work, work, "Independent SQLite readback", stdin=sql)
    if _db_bytes(path) != before:
        raise ValueError("Read-only Linkding query changed the fixture")
    return {"raw": raw.decode("utf-8"), "state": _json(raw)}


def replay(archives, python, work):
    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    for name in ("home", "tmp"):
        (work / name).mkdir(mode=0o700)
    inputs = {name: _read(HERE / (name if name == WORKER else f"fixtures/{name}"), REPLY_LIMIT) for name in INPUTS}
    for name, raw in inputs.items():
        if sha256(raw).hexdigest() != INPUTS[name]:
            raise ValueError(f"Unexpected Linkding fixture file: {name}")
    for name in (WORKER, PROFILE):
        (work / name).write_bytes(inputs[name])
    digests = {}
    for role in ARCHIVES:
        tree = work / role
        digests[role] = extract_archive(archives / f"{role}.tar", tree, role)
        # Both reviewed releases exclude this optional settings file in their container build.
        (tree / "siteroot/settings/dev.py").unlink()
        (tree / "data").mkdir(mode=0o700)
        (tree / "input.json").write_bytes(inputs[INPUT])
    command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={work}", "-f", str(work / PROFILE),
               "/usr/bin/arch", "-x86_64", str(python), "-I", "-B", str(work / WORKER)]
    tree = work / "baseline"
    if _canonical(_json(_run([*command, "seed"], work, tree, "Linkding seed", timeout=20))) != '{"owner_id":1}':
        raise ValueError("Linkding seed worker did not create the expected owner")
    seed_path = work / "seed.sqlite3"
    seed_bytes = _db_bytes(tree / DB)
    seed_path.write_bytes(seed_bytes)
    seed = _readback(seed_path, work, inputs[SQL])
    if _canonical(seed["state"]) != _canonical(SEED):
        raise ValueError("Unexpected Linkding preview seed")
    captures = {}
    for role in ARCHIVES:
        tree = work / role
        db = tree / DB
        shutil.copyfile(seed_path, db)
        before = _readback(db, work, inputs[SQL])
        if _db_bytes(db) != seed_bytes or before != seed:
            raise ValueError("Linkding did not start from the same SQLite seed")

        def preview(step, tree=tree):
            raw = _run([*command, step], work, tree, f"Linkding {step}")
            return AppResponse(**_json(raw))

        calls = asyncio.run(capture_steps({step: lambda step=step: preview(step) for step in STEPS}, work))
        after = _readback(db, work, inputs[SQL])
        if after != before:
            raise ValueError("Linkding preview changed bookmark, rule or tag state")
        captures[role] = {"source_archive_sha256": digests[role], "before_sql": before, "after_sql": after, "calls": calls}
    if _db_bytes(seed_path) != seed_bytes:
        raise ValueError("Linkding source fixture changed")
    packet = comparison(sha256(seed_bytes).hexdigest(), seed["state"],
                        captures["baseline"]["calls"], captures["reference"]["calls"])
    return {"schema": "patchtrial-linkding-preview-capture/v1", "case_id": CASE_ID,
            "app_transport": "django-in-process-test-client", "synapse_cli_version": SYNAPSE_VERSION,
            "synapse_sha256": ARTIFACT_SHA256, "fixture_inputs": INPUTS, "captures": captures,
            "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--app-python", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if sys.platform != "darwin" or not args.app_python.is_file() or not os.access(args.app_python, os.X_OK):
            raise ValueError("This curated case needs the reviewed macOS x86_64 Linkding interpreter")
        with TemporaryDirectory(prefix="linkding-815-capture-", dir=args.scratch.resolve(strict=True)) as directory:
            evidence = replay(args.archive_dir.resolve(strict=True), args.app_python.absolute(), Path(directory))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"Linkding preview stopped: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(evidence, sort_keys=True, indent=2, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
