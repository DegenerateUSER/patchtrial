"""Replay a pinned Linkding or Datasette case through the shared Synapse bridge."""
import argparse
import asyncio
from contextlib import closing
from hashlib import sha1, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile

from patchtrial.benchmark_verdict import SCHEMA, evaluate
from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps
from .app_worker import USER
from .cases import (
    CASES,
    datasette_json_observation,
    datasette_observation,
    datasette_pagination_observation,
    linkding_expectations,
    linkding_observation,
)


HERE = Path(__file__).resolve().parent
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_WORKER_REPLY = 65_536


def git(repo, home, *args):
    command = ["/usr/bin/git"]
    if sys.platform == "darwin" and os.uname().machine == "arm64":
        command = ["/usr/bin/arch", "-arm64", *command]
    return subprocess.check_output(
        [*command, "--no-pager", "--git-dir", str(repo), "-c", "protocol.allow=never", "-c",
         "core.hooksPath=/dev/null", "-c", "tar.umask=0022", *args],
        env={"PATH": os.defpath, "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
             "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        stderr=subprocess.PIPE, timeout=15,
    )


def extract(repo, home, root, commit, paths):
    expected = {}
    total = 0
    for row in git(repo, home, "ls-tree", "-rlz", commit, "--", *paths).split(b"\0")[:-1]:
        header, _, name = row.partition(b"\t")
        mode, kind, oid, size = header.split()
        if mode not in (b"100644", b"100755") or kind != b"blob" or not re.fullmatch(rb"[0-9a-f]{40}", oid):
            raise ValueError("Expected ordinary pinned app source files")
        length = int(size)
        total += length
        expected[name.decode("utf-8")] = (oid.decode("ascii"), length)
    if not expected or total > MAX_ARCHIVE:
        raise ValueError("Pinned app files missing or too large")
    archive = git(repo, home, "archive", "--format=tar", commit, "--", *paths)
    if len(archive) > MAX_ARCHIVE:
        raise ValueError("Pinned app tar archive exceeds the size limit")
    observed = set()
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as tar:
        entries = tar.getmembers()
        for member in entries:
            if member.isdir():
                if not any(name.startswith(member.name.rstrip("/") + "/") for name in expected):
                    raise ValueError("Unexpected directory in app archive")
                continue
            if not member.isfile() or member.name in observed or member.name not in expected:
                raise ValueError("Unexpected archive member")
            stream = tar.extractfile(member)
            if stream is None:
                raise ValueError("Missing archived source payload")
            with stream:
                data = stream.read()
            oid = sha1(f"blob {len(data)}\0".encode("ascii") + data, usedforsecurity=False).hexdigest()
            if expected[member.name] != (oid, len(data)):
                raise ValueError("Archived app bytes differ from the pinned Git blob")
            observed.add(member.name)
        if observed != expected.keys():
            raise ValueError("Incomplete archived app files")
        tar.extractall(root, entries, filter="data")
    return sha256(archive).hexdigest()


def worker(python, root, home, app, action):
    with TemporaryFile(dir=home) as stdout, TemporaryFile(dir=home) as stderr:
        run = subprocess.run([str(python), "-I", "-B", str(HERE / "app_worker.py"), app, action],
            cwd=root, env={"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(home), "TZ": "UTC", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=12 if action == "seed" else 6, check=False)
        if run.returncode:
            stderr.seek(max(0, stderr.tell() - 1600))
            diagnostic = stderr.read(1600).decode("utf-8", errors="replace").strip()
            raise ValueError(f"{app} {action} failed (exit {run.returncode}): {diagnostic}")
        stdout.seek(0)
        raw = stdout.read(MAX_WORKER_REPLY + 1)
        if len(raw) > MAX_WORKER_REPLY:
            raise ValueError("App worker reply exceeds the capture limit")
    return json.loads(raw)


def bookmark_rows(db, owner):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        users = connection.execute("SELECT id FROM auth_user WHERE username = ?", (USER,)).fetchall()
        rows = list(connection.execute("SELECT id, owner_id, url FROM bookmarks_bookmark ORDER BY id"))
    if users != [(owner,)] or any(row_owner != owner for _, row_owner, _ in rows):
        raise ValueError("Unexpected bookmark owner in disposable fixture")
    return [{"id": bookmark_id, "url": url} for bookmark_id, _, url in rows]


def numeric_expectations(seed):
    with closing(sqlite3.connect(seed.as_uri() + "?mode=ro", uri=True)) as oracle:
        def ids(value):
            return [item[0] for item in oracle.execute("SELECT id FROM adjusted WHERE value > ? ORDER BY id", (value,))]
        return {"control": {"above_two": ids(2)},
                "baseline": {"above_three_point_five": ids("3.5"), "above_negative_two": ids("-2")},
                "fixed": {"above_three_point_five": ids(3.5), "above_negative_two": ids(-2)}}


def json_expectations(seed):
    raw_rows, decoded_rows = [], []
    with closing(sqlite3.connect(seed.as_uri() + "?mode=ro", uri=True)) as oracle:
        for ident, raw, kind in oracle.execute("SELECT id, value, json_type(value) FROM t ORDER BY id"):
            if kind != "array":
                raise ValueError("Expected a JSON array in the Datasette seed")
            elements = [value for (value,) in oracle.execute(
                "SELECT value FROM json_each(?) ORDER BY key", (raw,)
            )]
            raw_rows.append({"id": ident, "value": raw})
            decoded_rows.append({"id": ident, "value": elements})
    return {"control": {"rows": raw_rows}, "baseline": {"rows": raw_rows}, "fixed": {"rows": decoded_rows}}


def pagination_expectations(seed):
    with closing(sqlite3.connect(seed.as_uri() + "?mode=ro", uri=True)) as oracle:
        oracle.row_factory = sqlite3.Row
        by_id = [dict(row) for row in oracle.execute("SELECT id, status FROM items ORDER BY id")]
        by_status = [dict(row) for row in oracle.execute("SELECT id, status FROM items ORDER BY status, id")]
    rows = {row["id"]: row for row in by_id}
    # The historical preflight repeated z and skipped c at the first cursor.
    baseline = [rows[ident] for ident in ("z", "m", "z", "a", "q", "y")]
    return {"control": {"rows": by_id}, "baseline": {"rows": baseline}, "fixed": {"rows": by_status}}


DATASETTE_CASES = {
    "datasette-1681": ("readings.db", numeric_expectations, datasette_observation),
    "datasette-3003": ("bench.db", json_expectations, datasette_json_observation),
    "datasette-3054": ("bench.db", pagination_expectations, datasette_pagination_observation),
}


def replay(case_id, repo, python, directory):
    case = CASES[case_id]
    fixture = (HERE / "fixtures" / case.fixture).read_bytes()
    if sha256(fixture).hexdigest() != case.fixture_sha256:
        raise ValueError("Benchmark fixture changed from the reviewed bytes")
    if git(repo, directory, "rev-parse", case.reference + "^").strip().decode("ascii") != case.baseline:
        raise ValueError("Pinned baseline and reference ancestry do not match")
    roots, archive_hashes = {}, {}
    for role, revision in (("baseline", case.baseline), ("reference", case.reference)):
        root = directory / role
        root.mkdir()
        roots[role] = root
        archive_hashes[role] = extract(repo, directory, root, revision, case.extract)

    owner = None
    if case.app == "linkding":
        for root in roots.values():
            (root / "data").mkdir()
        owner = worker(python, roots["baseline"], directory, case.app, "seed")["owner_id"]
        relative_db = Path("data/db.sqlite3")
        seed = directory / "seed.db"
        shutil.copyfile(roots["baseline"] / relative_db, seed)
        if type(owner) is not int or owner < 1 or bookmark_rows(seed, owner):
            raise ValueError("Unexpected initial Linkding fixture")
        expected = linkding_expectations()
    else:
        relative_db, expect, observe_datasette = DATASETTE_CASES[case_id]
        seed = directory / "seed.db"
        with closing(sqlite3.connect(seed)) as seed_db:
            seed_db.executescript(fixture.decode("utf-8"))
            seed_db.commit()
        expected = expect(seed)
    seed_bytes = seed.read_bytes()
    seed_sha = sha256(seed_bytes).hexdigest()
    packet = {"schema": SCHEMA, "case_id": case_id, "baseline_commit": case.baseline,
              "reference_commit": case.reference, "seed_sha256": seed_sha, "expectations": expected, "builds": {}}
    captures = {}
    for role, root in roots.items():
        db = root / relative_db
        shutil.copyfile(seed, db)
        original = db.read_bytes()
        if original != seed_bytes:
            raise ValueError("App copy did not start from the same seed")
        if owner is not None:
            (root / "input.html").write_bytes(fixture)
            initial = bookmark_rows(db, owner)
        else:
            initial = None
        pre_import_db_sha = None
        post_import = None

        def observe(step):
            nonlocal pre_import_db_sha, post_import
            importing = owner is not None and step == "import-bookmarks"
            if importing:
                if bookmark_rows(db, owner):
                    raise ValueError("Linkding import must begin with no bookmarks")
                pre_import_db_sha = sha256(db.read_bytes()).hexdigest()
            response = AppResponse(**worker(python, root, directory, case.app, step))
            if importing:
                # Read committed rows after the import worker has exited, before dispatching any GET.
                post_import = bookmark_rows(db, owner)
            return response

        evidence = asyncio.run(capture_steps({step: (lambda step=step: observe(step)) for step in case.steps}, directory))
        if owner is not None:
            durable = bookmark_rows(db, owner)
            if pre_import_db_sha is None or post_import is None:
                raise ValueError("Missing independent SQLite read at the import boundary")
            if durable != post_import:
                raise ValueError("Listing changed the committed bookmark rows")
            control, outcome = linkding_observation(evidence, initial, post_import)
            state = {"owner_id": owner, "before_sqlite_rows": initial, "pre_import_db_sha256": pre_import_db_sha,
                     "pre_import_sqlite_rows": [], "post_import_sqlite_rows": post_import,
                     "after_listing_sqlite_rows": durable}
        else:
            if db.read_bytes() != seed_bytes:
                raise ValueError("Read-only Datasette fixture changed")
            control, outcome = observe_datasette(evidence)
            state = {"sqlite_unchanged": True}
        packet["builds"][role] = {"commit": getattr(case, role), "seed_sha256": sha256(original).hexdigest(),
                                 "control": control, "outcome": outcome}
        captures[role] = {"source_archive_sha256": archive_hashes[role], "calls": evidence, "state": state}
    if seed.read_bytes() != seed_bytes:
        raise ValueError("Pristine benchmark seed changed")
    return {"case_id": case_id, "schema": "patchtrial-synapse-capture/v2", "fixture_sha256": case.fixture_sha256,
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--git-dir", type=Path, required=True, help="Trusted local bare Git repo with both pinned revisions")
    parser.add_argument("--app-python", type=Path, required=True, help="Trusted, dedicated venv's bin/python")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing directory for disposable state")
    args = parser.parse_args()
    try:
        repo = args.git_dir.resolve(strict=True)
        python = args.app_python.absolute()  # preserve the virtual environment entry symlink
        if not repo.is_dir() or not python.is_file() or not (python.parent.parent / "pyvenv.cfg").is_file():
            raise ValueError("Expected a local bare Git directory and a dedicated virtual environment")
        with TemporaryDirectory(prefix="patchtrial-curated-", dir=args.scratch) as temporary:
            evidence = replay(args.case, repo, python, Path(temporary).resolve())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        cause = getattr(exc, "__cause__", None)
        print(f"Historical benchmark stopped: {exc}" + (f": {cause}" if cause else ""), file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
