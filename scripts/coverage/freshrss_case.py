"""Fixed FreshRSS #9552 offline OPML replay for the Linux coverage runner."""
from hashlib import sha1, sha256
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from tempfile import TemporaryDirectory, TemporaryFile

CASE = "freshrss-9552"
BASE = "8e281292f98ccbb6b8a3fab4d798b12145f3277d"
FIX = "02aaa56aca7972c6d5a1ab1b81543cb415217fbe"
URL = "https://github.com/FreshRSS/FreshRSS.git"
TREES = {
    "e7968305c93606e1627e5941e0b7b4c61d98ffaf": BASE,
    "73a8c1f136872417b4854b7ec6a9bc52a9f5b56f": FIX,
}
FIXTURES = Path(__file__).resolve().parents[2] / "benchmarks/fixtures"
OPML = "freshrss-9551.opml"
SQL = "freshrss-9551.sql"
INPUTS = {
    OPML: "3a9f872e9e55746b41970086113d017f6f76427f6bf9c995d99bf6a57bb5daf0",
    SQL: "cb4e1be7dba221c6d875fbb3d52216c58b970582b22edb64ef0da0e54970377d",
}
DB = Path("users/fixture/db.sqlite")
DEFAULT = "Uncategorized"
NEWS = ["News", "https://example.test/news.xml"]
SEED = {"integrity": "ok", "categories": [DEFAULT], "feeds": [], "entries": 0}
CONTROL = {"integrity": "ok", "categories": ["News", DEFAULT], "feeds": [NEWS], "entries": 0}
EXPECTED_BASE = {"control": CONTROL, "outcome": {"categories": [], "feeds": []}}
EXPECTED_FIX = {"control": CONTROL, "outcome": {"categories": ["42", "90"], "feeds": [
    ["42", "https://example.test/42.xml"], ["90", "https://example.test/90.xml"],
]}}


def _require_namespace():
    if sys.platform != "linux" or [name for _, name in socket.if_nameindex()] != ["lo"]:
        raise ValueError("FreshRSS requires a caller-created Linux loopback-only network namespace")
    effective_uid = os.geteuid()
    maps = (tuple(map(int, line.split())) for line in Path("/proc/self/uid_map").read_text().splitlines())
    if not any(start <= effective_uid < start + count and parent + effective_uid - start != 0
               for start, parent, count in maps if (start, parent, count) != (0, 0, 4294967295)):
        raise ValueError("FreshRSS requires an unprivileged user namespace")
    for family in ("-4", "-6"):
        route = subprocess.run(["ip", family, "route", "show", "default"], check=True, capture_output=True,
                               env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}, timeout=5)
        if route.stdout.strip():
            raise ValueError("FreshRSS namespace must not have a default route")


def _read_file(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_size > limit:
            raise ValueError(f"Expected a bounded regular file: {path.name}")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"File exceeds the read limit: {path.name}")
    return raw


def _git_object(kind, raw):
    return sha1(kind + b" " + str(len(raw)).encode("ascii") + b"\0" + raw).digest()


def _source_tree(directory, *, root=True):
    # Verify the actual executed bytes and modes, without trusting Git metadata
    # or requiring Git inside the namespace. Accept ordinary checkout/export trees.
    entries = []
    for path in directory.iterdir():
        if root and path.name == ".git":
            continue
        name = os.fsencode(path.name)
        mode = path.lstat().st_mode
        key = name
        if stat.S_ISDIR(mode):
            child = _source_tree(path, root=False)
            if child is None:
                continue
            bits, key = b"40000", name + b"/"
        elif stat.S_ISLNK(mode):
            bits, child = b"120000", _git_object(b"blob", os.fsencode(os.readlink(path)))
        elif stat.S_ISREG(mode):
            bits = b"100755" if mode & stat.S_IXUSR else b"100644"
            child = _git_object(b"blob", _read_file(path, 16 * 1024 * 1024))
        else:
            raise ValueError(f"Unexpected FreshRSS source file type: {path.name}")
        entries.append((key, bits + b" " + name + b"\0" + child))
    return _git_object(b"tree", b"".join(value for _, value in sorted(entries))) if entries else None


def _php(tool, source, work, script, *flags, expected_stderr=b""):
    env = {"HOME": str(work / "home"), "TMPDIR": str(work), "DATA_PATH": str(work / "data"),
           "PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}
    command = [tool, "-n", "-d", "display_errors=stderr", "-d", "ffi.enable=false",
               "-d", f"session.save_path={work / 'sessions'}", source / "cli" / script, *flags]
    with TemporaryFile(dir=work) as output, TemporaryFile(dir=work) as errors:
        result = subprocess.run(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=errors, timeout=15, check=False)
        errors.seek(0)
        detail = errors.read(1201)
        if result.returncode or detail != expected_stderr:
            raise ValueError(f"FreshRSS {script} failed (exit {result.returncode}): "
                             f"{detail.decode('utf-8', 'replace').strip()}")
        output.seek(0, os.SEEK_END)
        if output.tell() > 8192:
            raise ValueError(f"FreshRSS {script} exceeded the observation size limit")


def _readback(db, sql):
    def checked_bytes():
        if (db.lstat().st_nlink != 1 or any(os.path.lexists(str(db) + suffix)
                                           for suffix in ("-wal", "-shm", "-journal"))):
            raise ValueError("Expected a standalone FreshRSS fixture database")
        return _read_file(db, 1_048_576)

    before = checked_bytes()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        rows = connection.execute(sql.decode("utf-8")).fetchall()
    if len(rows) != 1 or len(rows[0]) != 1 or checked_bytes() != before:
        raise ValueError("Unexpected SQLite readback or changed fixture bytes")
    state = json.loads(rows[0][0])
    if (type(state) is not dict or state.keys() != SEED.keys() or type(state["categories"]) is not list
            or type(state["feeds"]) is not list or any(type(row) is not list or len(row) != 2
                                                       for row in state["feeds"])):
        raise ValueError("Unexpected FreshRSS SQLite observation")
    return state


def run(source: Path, scratch: Path, tool: Path) -> dict:
    """Run one reviewed tree in the caller's existing no-egress namespace."""
    _require_namespace()
    source, scratch, tool = source.resolve(strict=True), scratch.resolve(), tool.resolve(strict=True)
    if not source.is_dir() or not tool.is_file() or not os.access(tool, os.X_OK):
        raise ValueError("Expected a FreshRSS source directory and a staged PHP executable")
    if scratch == source or scratch.is_relative_to(source):
        raise ValueError("FreshRSS scratch must be separate from the source tree")
    tree = _source_tree(source)
    if tree is None or tree.hex() not in TREES:
        raise ValueError("FreshRSS source differs from the pinned direct parent and landed trees")
    inputs = {name: _read_file(FIXTURES / name, 8192) for name in INPUTS}
    if any(sha256(raw).hexdigest() != INPUTS[name] for name, raw in inputs.items()):
        raise ValueError("FreshRSS inputs differ from the reviewed #9551 fixture")

    scratch.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(prefix="freshrss-9552-", dir=scratch) as directory:
        work = Path(directory)
        for name in ("home", "sessions"):
            (work / name).mkdir(mode=0o700)
        data = work / "data"
        shutil.copytree(source / "data", data)
        opml = work / OPML
        opml.write_bytes(inputs[OPML])
        _php(tool, source, work, "do-install.php", "--default-user=fixture", "--db-type=sqlite",
             "--auth-type=form", "--allow-anonymous=false", "--allow-anonymous-refresh=false",
             "--disable-update=true", "--api-enabled=false", expected_stderr="FreshRSS install…\n".encode())
        _php(tool, source, work, "create-user.php", "--user=fixture", "--no-default-feeds")
        if _readback(data / DB, inputs[SQL]) != SEED:
            raise ValueError("Unexpected FreshRSS seed; not an OPML verdict")
        _php(tool, source, work, "import-for-user.php", "--user=fixture", f"--filename={opml}")
        after = _readback(data / DB, inputs[SQL])
        if _read_file(opml, 8192) != inputs[OPML] or _source_tree(source) != tree:
            raise ValueError("FreshRSS source or OPML changed during replay")

    return {
        "control": {"integrity": after["integrity"], "entries": after["entries"],
                    "categories": [name for name in after["categories"] if name in ("News", DEFAULT)],
                    "feeds": [row for row in after["feeds"] if row[1] == NEWS[1]]},
        "outcome": {"categories": [name for name in after["categories"] if name not in ("News", DEFAULT)],
                    "feeds": [row for row in after["feeds"] if row[1] != NEWS[1]]},
    }
