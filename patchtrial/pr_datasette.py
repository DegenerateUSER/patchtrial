"""Reviewed Datasette #1980 execution: fixed archives, one frozen fixture, no network."""
from contextlib import nullcontext
from hashlib import sha256
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

from .benchmark_verdict import _hex, evaluate, loads_evidence_json
from .pr_datasette_support import oracle
from .pr_synapse import LINUX_PYTHON, _sandbox, _wire


CASE = "datasette-1980"
SUPPORT = Path(__file__).resolve().with_name("pr_datasette_support")
FIXTURE_SHA = "40f741caa1a02ca02c6ed3c8de94054c22efec0c9c9838437e29316386c8c262"
CONFIG_SHA = "f75362b85aa494cdafeb19fa27ff8227f78a5fdf950654ee80762fb6cb0e85e3"
PINS = {
    "base": (oracle.BASELINE_COMMIT, "cea10fe53e472af8ac7b182c9fd8ffbbecc93a8f5bbc75ec93db6bb10d4dece3"),
    "fix": (oracle.OFFICIAL_FIX_COMMIT, "ee71477870c14075fd4bec31bf0e5ba7b2bfb7e6a4e6192b8a813e9898fcdeba"),
    "noop": ("122cfdc7c7e07ba19deb59b547363b6b0e919b61", "d70ea3154e36a750fff0a6a7bc636bc20e5737b1eab491f007a9cd14e632582e"),
}
SOURCE_TREES = {
    "base": "03254b6dae1279715ef9fad60028202c245966b009ceb4ea8f1e93a377789cf6",
    "fix": "86bdcb9d550f0ea1b8bce62e81d25adcfab88494cc2eee0a415e4c7a6acded60",
    "noop": "03254b6dae1279715ef9fad60028202c245966b009ceb4ea8f1e93a377789cf6",
}


def _pinned(path, expected, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        size = os.fstat(stream.fileno())
        if not stat.S_ISREG(size.st_mode) or not 0 < size.st_size <= limit:
            raise ValueError("Expected a bounded regular reviewed input")
        raw = stream.read(limit + 1)
    if sha256(raw).hexdigest() != expected:
        raise ValueError("Reviewed fixture or source pin mismatch")
    return raw


def fixture():
    database, config = SUPPORT / "fixture.db", SUPPORT / "metadata.json"
    _pinned(database, FIXTURE_SHA, 65_536)
    _pinned(config, CONFIG_SHA, 16_384)
    return database, config


def _tree(source):
    manifest = {}
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Unexpected source entry")
        if path.is_file():
            manifest[path.relative_to(source).as_posix()] = sha256(path.read_bytes()).hexdigest()
    return sha256(_wire(manifest)).hexdigest()


def _stage(inputs, runtime, role):
    _, archive = PINS[role]
    root = runtime / role
    root.mkdir()
    source, scratch = root / "source", root / "tmp"
    source.mkdir()
    scratch.mkdir()
    raw = _pinned(inputs / CASE / f"source-{role}.tar", archive, 3_000_000)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        members = tar.getmembers()
        if not members or len(members) > 512 or any(not (item.isfile() or item.isdir()) for item in members):
            raise ValueError("Invalid reviewed source archive")
        tar.extractall(source, members=members, filter="data")
    src_before = _tree(source)
    if src_before != SOURCE_TREES[role]:
        raise ValueError("The extracted Datasette source differs from its reviewed tree")
    pins = fixture()
    db, config = root / "fixture.db", root / "metadata.json"
    for local, pin in zip((db, config), pins, strict=True):
        shutil.copyfile(pin, local)
        local.chmod(0o400)
    _pinned(db, FIXTURE_SHA, 65_536)
    _pinned(config, CONFIG_SHA, 16_384)
    return root, source, scratch, db, config, src_before


def _capture(staged, role, worker):
    commit, archive = PINS[role]
    root, source, scratch, db, config, src_before = staged
    if worker is None:
        command = nullcontext([*_sandbox(scratch), sys.executable, "-I", "-B", str(SUPPORT / "probe.py"),
                               str(source), str(db), str(config)])
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(root), "TMPDIR": str(scratch)}
    else:
        from .pr_linux_worker import Mount

        command = worker.command([LINUX_PYTHON, "-I", "-B", "/support/probe.py", "/source",
                                  "/fixture/fixture.db", "/fixture/metadata.json"], timeout=19, cwd="/source",
            mounts=(Mount(source, "/source"), Mount(SUPPORT / "probe.py", "/support/probe.py"),
                    Mount(db, "/fixture/fixture.db"), Mount(config, "/fixture/metadata.json")))
        env = None
    with command as argv, (root / "app.stderr").open("wb") as error, subprocess.Popen(
        argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=error,
    ) as child:
        try:
            stdout, _ = child.communicate(timeout=23)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate(timeout=3)
            raise
        if child.returncode != 0 or not 0 < len(stdout) <= 262_144:
            raise RuntimeError("The reviewed Datasette subprocess failed")
    app = loads_evidence_json(stdout)
    if type(app) is not dict or app.keys() != {"runtime", "responses"}:
        raise ValueError("Invalid Datasette capture")
    if _tree(source) != src_before or any(scratch.iterdir()):
        raise ValueError("The Datasette source or disposable scratch changed")
    _pinned(db, FIXTURE_SHA, 65_536)
    _pinned(config, CONFIG_SHA, 16_384)
    return {"role": role, "commit": commit, "archive_sha256": archive, "run_id": uuid4().hex,
            "process_id": child.pid, "source_tree_sha256": src_before,
            "fixture_sha256": FIXTURE_SHA, "config_sha256": CONFIG_SHA, **app}


def capture_datasette(inputs, runtime, role):
    return _capture(_stage(inputs, runtime, role), role, None)


def capture_pair(inputs, runtime, candidate, *, stop=None, worker=None):
    roles = ("base", candidate)
    staged = [_stage(inputs, runtime, role) for role in roles]
    captures = []
    for role, case in zip(roles, staged, strict=True):
        if stop is not None and stop.is_set():
            raise RuntimeError("The replay was cancelled")
        captures.append(_capture(case, role, worker))
    return captures


def review_description(candidate):
    if candidate not in ("fix", "noop"):
        raise ValueError("Choose the pinned upstream fix or same-tree no-op")
    db, config = fixture()
    return {"case_id": CASE, "candidate": candidate, "baseline_commit": PINS["base"][0],
            "reference_commit": PINS[candidate][0], "baseline_archive_sha256": PINS["base"][1],
            "candidate_archive_sha256": PINS[candidate][1], "fixture_sha256": FIXTURE_SHA,
            "config_sha256": CONFIG_SHA, "assertions": oracle.expectations(db, config),
            "execution_scope": {"tool": "capture_sort_menu", "steps": ["base", candidate],
                                "operation": "Read the Datasette sort menu and controls from a frozen fixture."},
            "worker": {"kind": "macos-arm64-seatbelt-local", "image_id": None,
                       "schema": "patchtrial-pr-datasette-1980/v1"}}


def compare_captures(candidate, captures, *, linux=False):
    if type(captures) is not list or len(captures) != 2:
        raise ValueError("Two independent app captures are required")
    pins = review_description(candidate)
    with TemporaryDirectory(prefix="patchtrial-datasette-oracle-") as name:
        root = Path(name)
        evidence = []
        expected_system = ("Linux", "aarch64") if linux else ("Darwin", "arm64")
        for role, capture in zip(("base", candidate), captures, strict=True):
            if (type(capture) is not dict or capture.get("role") != role or
                (capture.get("commit"), capture.get("archive_sha256")) != PINS[role] or
                (capture.get("fixture_sha256"), capture.get("config_sha256")) != (FIXTURE_SHA, CONFIG_SHA) or
                type(capture.get("process_id")) is not int or capture["process_id"] <= 0 or
                not _hex(capture.get("run_id"), 32) or capture.get("source_tree_sha256") != SOURCE_TREES[role]):
                raise ValueError("App provenance did not match the reviewed capture")
            runtime = capture.get("runtime")
            if type(runtime) is not dict or (runtime.get("system"), runtime.get("machine")) != expected_system:
                raise ValueError("Capture runtime does not match the reviewed platform")
            place = root / role
            place.mkdir()
            responses = capture["responses"]
            if type(responses) is not dict or responses.keys() != oracle._RESPONSES.keys():
                raise ValueError("Missing actual Datasette responses")
            manifest = {}
            for name, data in responses.items():
                if type(data) is not dict or data.keys() != {"path", "status", "content_type", "body"}:
                    raise ValueError("Invalid Datasette observation")
                body = data["body"].encode("utf-8")
                if len(body) > 65_536:
                    raise ValueError("Datasette body exceeded limit")
                _, filename, _ = oracle._RESPONSES[name]
                (place / filename).write_bytes(body)
                manifest[name] = {key: data[key] for key in ("path", "status", "content_type")} | {
                    "filename": filename, "size": len(body), "sha256": sha256(body).hexdigest(),
                }
            (place / "app.json").write_bytes(_wire({"commit": capture["commit"],
                "seed_sha256": FIXTURE_SHA, "responses": manifest}))
            evidence.append(place)
        if (captures[0]["run_id"] == captures[1]["run_id"] or captures[0]["process_id"] == captures[1]["process_id"] or
                (candidate == "noop" and captures[0]["source_tree_sha256"] != captures[1]["source_tree_sha256"])):
            raise ValueError("The app executions were not independent or the no-op tree differed")
        db, config = fixture()
        packet = oracle.comparison(db, config, *evidence)
    if packet["reference_commit"] != pins["reference_commit"]:
        raise ValueError("Observed candidate was not the reviewed one")
    return evaluate(packet), packet
