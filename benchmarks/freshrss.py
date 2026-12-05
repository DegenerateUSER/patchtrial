"""Replay the pinned FreshRSS #8694 unread-count route through shared Synapse."""
import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from patchtrial.benchmark_verdict import SCHEMA, evaluate
from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps
from . import freshrss_case as case
from .run import extract, git


FIXTURES = Path(__file__).resolve().parent / "fixtures"
SQL = "freshrss-8694.sql"
SQL_SHA = "011f98fab0c3b7442946e39ce8aca52c8b308b4a66bdff1741c9f1dd895cb061"
CONFIG = "freshrss-8694-config.php"
CONFIG_SHA = "6ac785c5fc5313f2f8ae0ac118aa53a203cc74cedc234acc77d256d92d9209f0"
TEMPLATE = "app/views/javascript/nbUnreadsPerFeed.phtml"
PINS = (("baseline", case.BASELINE, "3fc6ed885ada0ca9c567af68d112d5421822ce971cd269b6b688ae28b2d46b37"),
        ("reference", case.REFERENCE, "54635b8bccef641894879ae05ec1aeec44a9d0ac506b1e7fff758e1b5bf73bc6"))
# This route uses only these runtime folders. List the bundled OPML package's
# actual code and license explicitly: its Git export rules omit three metadata
# files that ls-tree still reports. Keep the shared extractor strict.
SOURCE = ("app", "cli", "data", "p/i", "constants.php", "config.default.php",
          "config-user.default.php", "extensions", "opml.default.xml", "lib/Minz", "lib/core-extensions",
          "lib/favicons.php", "lib/http-conditional.php", "lib/lib_date.php", "lib/lib_install.php", "lib/lib_rss.php",
          "lib/marienfressinaud/lib_opml/LICENSE", "lib/marienfressinaud/lib_opml/src",
          "lib/phpgt", "lib/phpmailer", "lib/simplepie")
CURL = "/usr/bin/curl"


def _curl_environment(scratch):
    return {"PATH": os.defpath, "HOME": str(scratch), "TMPDIR": str(scratch), "LC_ALL": "C"}


def _supports_streaming_limit(banner: bytes) -> bool:
    match = re.match(rb"curl ([0-9]{1,3})\.([0-9]{1,3})\.[0-9]{1,3}(?:\s|$)", banner)
    return match is not None and (int(match[1]), int(match[2])) >= (8, 4)


def request_unreads(port: int, scratch: Path) -> AppResponse:
    """Bound one real local HTTP request in wall time and response bytes."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Expected the fixture's assigned loopback port")
    # curl enforces an overall transfer deadline, unlike a per-socket read timeout.
    # No curl config, credential sources, proxies, redirects or other URLs are used.
    with NamedTemporaryFile(prefix="unread-body-", dir=scratch) as result:
        cmd = [CURL, "--disable", "--silent", "--show-error", "--no-location",
               "--noproxy", "*", "--proto", "=http", "--connect-timeout", "1", "--max-time", "4",
               "--max-filesize", str(case.MAX_BODY), "--header", "Accept: application/json",
               "--output", result.name, "--write-out", "%{http_code}\n%{content_type}\n%header{location}\n",
               f"http://127.0.0.1:{port}{case.ROUTE}"]
        received = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_curl_environment(scratch), timeout=6)
        if received.returncode or received.stderr:
            detail = received.stderr.decode("utf-8", errors="replace")[:480].strip()
            raise ValueError(f"FreshRSS HTTP client failed (exit {received.returncode}): {detail}")
        metadata = received.stdout.split(b"\n")
        if len(metadata) != 4 or metadata[-1] or re.fullmatch(rb"[2-5][0-9]{2}", metadata[0]) is None:
            raise ValueError("Invalid FreshRSS HTTP client metadata")
        raw = result.read(case.MAX_BODY + 1)
        if len(raw) > case.MAX_BODY:
            raise ValueError("FreshRSS body exceeds the capture limit")
    return AppResponse("GET", case.ROUTE, int(metadata[0]), {
        "content_type": metadata[1].decode("ascii"), "redirect": bool(metadata[2]),
        "raw": raw.decode("utf-8"), "sha256": sha256(raw).hexdigest()})


def _unchanged(db, seed_bytes):
    if db.read_bytes() != seed_bytes or any(
            db.with_name(db.name + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("Read-only FreshRSS fixture changed")


def replay(repo: Path, php: Path, root: Path):
    from . import freshrss_app as app

    sql = (FIXTURES / SQL).read_bytes()
    if sha256(sql).hexdigest() != SQL_SHA or sha256((FIXTURES / CONFIG).read_bytes()).hexdigest() != CONFIG_SHA:
        raise ValueError("FreshRSS inputs differ from the reviewed fixture")
    curl_version = subprocess.check_output((CURL, "--disable", "--version"), stdin=subprocess.DEVNULL,
                                           stderr=subprocess.PIPE, env=_curl_environment(root), timeout=5)
    if not _supports_streaming_limit(curl_version):
        raise ValueError("FreshRSS requires curl 8.4+ for streamed response limits")
    if git(repo, root, "rev-parse", "--is-bare-repository").strip() != b"true":
        raise ValueError("Expected a trusted local bare FreshRSS repository")
    if (git(repo, root, "rev-parse", case.REFERENCE + "^").strip().decode("ascii") != case.BASELINE or
            git(repo, root, "diff", "--name-only", case.BASELINE, case.REFERENCE).strip() != TEMPLATE.encode("ascii")):
        raise ValueError("Unexpected pinned FreshRSS ancestry or change set")

    archives, trees = {}, {}
    for role, revision, template_hash in PINS:
        tree = root / role
        tree.mkdir()
        archives[role] = extract(repo, root, tree, revision, SOURCE)
        if sha256((tree / TEMPLATE).read_bytes()).hexdigest() != template_hash:
            raise ValueError(f"FreshRSS {role} did not match its reviewed template")
        trees[role] = tree

    seed = root / "seed-data"
    app.prepare_seed(trees["baseline"], seed, root / "setup-runtime", php, sql)
    if sha256((seed / "config.php").read_bytes()).hexdigest() != CONFIG_SHA:
        raise ValueError("FreshRSS seed configuration differs from the reviewed bytes")
    seed_db = seed / app.DB
    expected = case.expectations(seed_db)
    seed_bytes = seed_db.read_bytes()
    seed_sha = sha256(seed_bytes).hexdigest()
    packet = {"schema": SCHEMA, "case_id": case.CASE_ID, "baseline_commit": case.BASELINE,
              "reference_commit": case.REFERENCE, "seed_sha256": seed_sha, "expectations": expected, "builds": {}}
    captures = {}
    for role, revision, view in PINS:
        data = root / f"{role}-data"
        shutil.copytree(seed, data)
        if sha256((data / "config.php").read_bytes()).hexdigest() != CONFIG_SHA:
            raise ValueError("FreshRSS copy configuration differs from the reviewed bytes")
        db = data / app.DB
        _unchanged(db, seed_bytes)
        db.chmod(0o444)

        with app.serve(trees[role], data, root / f"{role}-runtime", php) as port:
            def read_counts():
                _unchanged(db, seed_bytes)
                result = request_unreads(port, root)
                _unchanged(db, seed_bytes)
                return result

            calls = asyncio.run(capture_steps(dict.fromkeys(case.STEPS, read_counts), root))
        _unchanged(db, seed_bytes)
        if case.expectations(db) != expected:
            raise ValueError("FreshRSS fixture's independent SQL checks changed")
        control, outcome = case.observation(calls)
        packet["builds"][role] = {"commit": revision, "seed_sha256": seed_sha,
                                  "control": control, "outcome": outcome}
        captures[role] = {"source_archive_sha256": archives[role], "template_sha256": view, "calls": calls,
                          "state": {"sqlite_unchanged": True, "fixture_server_closed": True}}
    _unchanged(seed_db, seed_bytes)
    return {"case_id": case.CASE_ID, "schema": "patchtrial-synapse-capture/v2", "fixture_sha256": SQL_SHA,
            "fixture_config_sha256": CONFIG_SHA, "synapse_cli_version": SYNAPSE_VERSION,
            "synapse_sha256": ARTIFACT_SHA256, "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git-dir", type=Path, required=True, help="Trusted local bare repo with both pins")
    parser.add_argument("--php", type=Path, required=True, help="Trusted PHP 8.4+ executable with SQLite")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing directory for disposable fixtures")
    args = parser.parse_args(argv)
    try:
        repo = args.git_dir.resolve(strict=True)
        php = args.php.resolve(strict=True)
        scratch = args.scratch.resolve(strict=True)
        if not repo.is_dir() or not php.is_file() or not os.access(php, os.X_OK) or not scratch.is_dir():
            raise ValueError("Expected a trusted local bare repo, PHP executable and scratch directory")
        with TemporaryDirectory(prefix="patchtrial-freshrss-", dir=scratch) as work:
            evidence = replay(repo, php, Path(work))
    except KeyboardInterrupt:
        print("FreshRSS historical replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        details = f": {exc.__cause__}" if exc.__cause__ is not None else ""
        print(f"FreshRSS historical replay stopped: {exc}{details}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
