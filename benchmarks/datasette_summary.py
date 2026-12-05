"""Fixed Datasette #2012 content-block replay, not a Datasette HTTP request."""
import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from benchmarks import datasette_summary_render as renderer
from patchtrial.benchmark_verdict import SCHEMA, evaluate

CASE_ID = "datasette-2012"
PINS = {
    "baseline": "b140f4d7346825e9ccd7fd94c1c8bd48cd0b7c38",
    "reference": "e4e6f9196245e03a2ba124f8ba0c6fa13f48ee2d",
}
SCOPE = "stock-template-content"
ROUTE = "/fixture/datasette-2012/summary"
PROFILE = Path(__file__).resolve().parent / "fixtures" / "kanboard-5376-offline.sb"
PROFILE_SHA = "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846"
SEEDS = {
    "one_view": (4096, "eaa3ee560f60aca5d1b7a02af8f472b6457e95c9a53b7d7ada4a61d458fd9021"),
    "two_views": (4096, "a33cc16be2c23d12c700739c9ef95910414fa22759407229be8ca7531862637f"),
    "mixed": (8192, "a5e533b5220c68d98f6c9269c65a868d48999b438d21e1440da534830ccad09f"),
    "table_only": (8192, "027a7db0769116bc817090df05a236bf654d6886cb4760fb93bb4fd788cffd7a"),
}
DDL = {
    "one_view": "CREATE VIEW alpha AS SELECT 1 AS n;",
    "two_views": "CREATE VIEW alpha AS SELECT 1 AS n; CREATE VIEW beta AS SELECT 2 AS n;",
    "mixed": "CREATE TABLE items (id INTEGER PRIMARY KEY); INSERT INTO items VALUES (1),(2); "
             "CREATE VIEW alpha AS SELECT id FROM items;",
    "table_only": "CREATE TABLE items (id INTEGER PRIMARY KEY); INSERT INTO items VALUES (1),(2);",
}
OUTCOMES = {"one_view": "0 tables1 view", "two_views": "0 tables2 views"}
CONTROLS = ("mixed", "table_only")


def seed_databases(root):
    """Create logical fixtures for unit tests; replay uses the pinned bytes instead."""
    if any(root.iterdir()):
        raise ValueError("Expected an empty SQLite fixture directory")
    for name, ddl in DDL.items():
        path = root / f"{name}.sqlite3"
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(ddl)
            conn.commit()
        path.chmod(0o400)


def fixture_files(root):
    files = {name: root / f"{name}.sqlite3" for name in SEEDS}
    if root.resolve(strict=True) != root or set(root.iterdir()) != set(files.values()):
        raise ValueError("Expected exactly four SQLite fixtures without sidecars")
    return files


def sqlite_state(root):
    """Independently read the sealed synthetic catalogs and control rows."""
    result = {}
    for name, path in fixture_files(root).items():
        if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) != 0o400:
            raise ValueError("Expected read-only regular SQLite fixtures")
        raw = renderer.bounded_read(path, SEEDS[name][0])
        if not raw:
            raise ValueError("Empty SQLite fixture")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            catalog = [list(row) for row in conn.execute(
                "SELECT type, name, tbl_name, rootpage, sql FROM main.sqlite_schema ORDER BY type, name")]
            tables = sum(row[0] == "table" for row in catalog)
            views = sum(row[0] == "view" for row in catalog)
            if tables not in (0, 1) or views not in (0, 1, 2) or not catalog or tables + views != len(catalog):
                raise ValueError("Unexpected catalog in the fixed summary fixture")
            rows = [list(row) for row in conn.execute("SELECT id FROM items ORDER BY id")] if tables else []
            schema_version, = conn.execute("PRAGMA schema_version").fetchone()
            if conn.total_changes or conn.execute("PRAGMA query_only").fetchone() != (1,):
                raise ValueError("Expected independent read-only SQLite evidence")
        phrases = [f"{tables} {'table' if tables == 1 else 'tables'}"]
        if tables:
            phrases[0] = f"{len(rows)} rows in {phrases[0]}"
        if views:
            phrases.append(f"{views} {'view' if views == 1 else 'views'}")
        result[name] = {"catalog": catalog, "items": rows, "schema_version": schema_version,
                        "bytes": len(raw), "mode": "0o400", "sha256": sha256(raw).hexdigest(),
                        "oracle": ", ".join(phrases)}
    return result


def observe(raw):
    """Return the exact text of the first summary p after each fixture h2."""
    if not 0 < len(raw) <= renderer.HTML_LIMIT or any(token in raw for token in (b"<!", b"<?", b"\0")):
        raise ValueError("Expected bounded declaration-free stock summary markup")
    try:
        root = ET.fromstring("<capture>" + raw.decode("ascii") + "</capture>")
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("Invalid stock summary markup") from exc
    heading = root[0] if len(root) else None
    if (len(root) != 1 + 3 * len(SEEDS) or (root.text or "").strip() or heading is None
            or heading.tag != "h1" or heading.attrib or len(heading) or heading.text != "Datasette"
            or any((node.tail or "").strip() for node in root)):
        raise ValueError("Unexpected Datasette content block")
    result = {}
    for index, name in enumerate(SEEDS):
        start = 1 + index * 3
        header, summary, links = root[start:start + 3]
        anchor = header[0] if len(header) == 1 else None
        if (header.tag != "h2" or set(header.attrib) - {"style"} or (header.text or "").strip()
                or anchor is None or anchor.tag != "a" or anchor.attrib != {"href": f"/{name}"}
                or len(anchor) or anchor.text != name or (anchor.tail or "").strip()
                or summary.tag != "p" or summary.attrib or len(summary) or not (summary.text or "").strip()
                or links.tag != "p" or links.attrib or not len(links) or any(node.tag != "a" for node in links)):
            raise ValueError(f"Unexpected summary structure for {name}")
        result[name] = summary.text
    return result


def seed_digest(state):
    digests = {name: state[name]["sha256"] for name in SEEDS}
    return sha256(json.dumps(digests, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def comparison(state, baseline, reference):
    baseline_nodes, reference_nodes = observe(baseline), observe(reference)
    if any(baseline_nodes[name] != reference_nodes[name] for name in CONTROLS):
        raise ValueError("Raw Datasette summary control changed")
    digest = seed_digest(state)
    oracle = {name: state[name]["oracle"] for name in SEEDS}
    expected = {"control": {name: oracle[name] for name in CONTROLS},
                "baseline": OUTCOMES.copy(), "fixed": {name: oracle[name] for name in OUTCOMES}}
    builds = {}
    for role, nodes in zip(PINS, (baseline_nodes, reference_nodes), strict=True):
        builds[role] = {"commit": PINS[role], "seed_sha256": digest,
                        "control": {name: " ".join(nodes[name].split()) for name in CONTROLS},
                        "outcome": {name: " ".join(nodes[name].split()) for name in OUTCOMES}}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": PINS["baseline"],
            "reference_commit": PINS["reference"], "seed_sha256": digest, "expectations": expected, "builds": builds}


def stage_read_only(destination, data):
    destination.mkdir(mode=0o700)
    for name, raw in data.items():
        path = destination / name
        path.write_bytes(raw)
        path.chmod(0o400)


def stage_sources(inputs, destination, role):
    if role not in PINS:
        raise ValueError("Unknown Datasette replay role")
    sources, digests = renderer.pinned_templates(inputs / role, role)
    stage_read_only(destination, sources)
    return digests


def stage_databases(inputs, destination):
    data = {}
    for name, path in fixture_files(inputs / "sqlite").items():
        length, digest = SEEDS[name]
        raw = renderer.bounded_read(path, length)
        if len(raw) != length or sha256(raw).hexdigest() != digest:
            raise ValueError(f"Unexpected reviewed SQLite input: {name}")
        data[path.name] = raw
    stage_read_only(destination, data)


def fragment_bytes(raw):
    if type(raw) is not str or not raw.isascii() or not 0 < len(raw) <= renderer.HTML_LIMIT:
        raise ValueError("Expected bounded ASCII Datasette HTML")
    return raw.encode("ascii")


def run_renderer(python, packages, root, role, profile):
    command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={root}", "-f", str(profile),
               str(python), "-I", "-S", "-B", "-X", f"pycache_prefix={root / 'unused-pycache'}",
               str(Path(renderer.__file__).resolve()), role, str(packages)]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "TMPDIR": str(root), "LC_ALL": "C", "TZ": "UTC"}
    result = subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=8, check=False)
    if result.returncode != 0 or result.stderr:
        raise ValueError(f"Datasette renderer exited {result.returncode}: "
                         + result.stderr[:1000].decode("utf-8", errors="replace"))
    if not 0 < len(result.stdout) <= 16384:
        raise ValueError("Unexpected Datasette renderer stdout size")
    packet = json.loads(result.stdout.decode("ascii"))
    if type(packet) is not dict or set(packet) != {"loaded_templates", "fragment", "template_sha256"}:
        raise ValueError("Unexpected Datasette renderer packet")
    digest = sha256(fragment_bytes(packet["fragment"])).hexdigest()
    return {**packet, "transport": SCOPE, "exit_code": result.returncode, "stderr": "", "fragment_sha256": digest}


def capture_record(call, role, seed, pins):
    step = f"render-{role}"
    if (role not in PINS or call.get("step") != step or call.get("tool") != "run_benchmark_step"
            or type(call.get("bridge_http")) is not int or call["bridge_http"] != 200):
        raise ValueError(f"Unexpected Datasette bridge observation for {role}")
    envelope = call.get("app")
    if (type(envelope) is not dict or envelope.keys() != {"method", "path", "status", "body"}
            or type(envelope["status"]) is not int
            or (envelope["method"], envelope["path"], envelope["status"]) != ("POST", ROUTE, 200)):
        raise ValueError(f"Unexpected Datasette fixture envelope for {role}")
    body = envelope["body"]
    required = {"transport", "exit_code", "stderr", "fragment", "fragment_sha256", "loaded_templates",
                "template_sha256", "seed_before_sha256", "seed_after_sha256"}
    if (type(body) is not dict or body.keys() != required or body["transport"] != SCOPE
            or type(body["exit_code"]) is not int or body["exit_code"] != 0 or body["stderr"] != ""
            or body["seed_before_sha256"] != seed or body["seed_after_sha256"] != seed
            or body["loaded_templates"] != list(pins) or body["template_sha256"] != pins):
        raise ValueError(f"Unexpected Datasette render observation for {role}")
    if sha256(fragment_bytes(body["fragment"])).hexdigest() != body["fragment_sha256"]:
        raise ValueError(f"Unexpected Datasette HTML digest for {role}")
    return {"step": step, "tool": call["tool"], "bridge_http": call["bridge_http"], "render": body}


def replay(inputs, python, packages, work):
    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    python_sha = renderer.binary_digest(python)
    profile_bytes = renderer.bounded_read(PROFILE, 133)
    if sha256(profile_bytes).hexdigest() != PROFILE_SHA:
        raise ValueError("Expected the reviewed offline profile")
    profile = work / "offline.sb"
    profile.write_bytes(profile_bytes)
    profile.chmod(0o400)
    database = work / "sqlite"
    stage_databases(inputs, database)
    initial = sqlite_state(database)
    if {name: record["sha256"] for name, record in initial.items()} != {name: pin[1] for name, pin in SEEDS.items()}:
        raise ValueError("The staged SQLite bytes are not the reviewed fixtures")
    seed = seed_digest(initial)
    roots, pins = {}, {}
    for role in PINS:
        root = roots[role] = work / role
        root.mkdir(mode=0o700)
        pins[role] = stage_sources(inputs, root / "source", role)

    def render(role):
        before = sqlite_state(database)
        if before != initial:
            raise ValueError("The SQLite fixture changed before the render")
        observed = run_renderer(python, packages, roots[role], role, profile)
        after = sqlite_state(database)
        if after != before:
            raise ValueError("The SQLite fixture changed during the render")
        return AppResponse("POST", ROUTE, 200, {**observed, "seed_before_sha256": seed_digest(before),
                                               "seed_after_sha256": seed_digest(after)})

    calls = asyncio.run(capture_steps({f"render-{role}": lambda role=role: render(role) for role in PINS}, work))
    captures = {role: capture_record(call, role, seed, pins[role]) for role, call in zip(PINS, calls, strict=True)}
    final = sqlite_state(database)
    if final != initial or renderer.binary_digest(python) != python_sha:
        raise ValueError("Unexpected replay input drift")
    baseline, reference = (fragment_bytes(captures[role]["render"]["fragment"]) for role in PINS)
    packet = comparison(initial, baseline, reference)
    return {"schema": "patchtrial-datasette-index-summary-capture/v1", "case_id": CASE_ID, "scope": SCOPE,
            "render_python_sha256": python_sha,
            "render_packages": {name: {"version": spec[0], "record_sha256": spec[1]}
                                for name, spec in renderer.PACKAGES.items()},
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "sqlite_before": initial, "sqlite_after": final, "captures": captures,
            "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("inputs", "render-python", "packages", "scratch"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        inputs, python, packages, scratch = (path.resolve(strict=True)
            for path in (args.inputs, args.render_python, args.packages, args.scratch))
        info = scratch.stat()
        if not inputs.is_dir() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected reviewed inputs and an owner-only scratch directory")
        with TemporaryDirectory(prefix="patchtrial-datasette-summary-", dir=scratch) as directory:
            evidence = replay(inputs, python, packages, Path(directory))
    except KeyboardInterrupt:
        print("Datasette summary replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError, ExceptionGroup) as exc:
        detail = f": {exc.__cause__}" if exc.__cause__ else ""
        print(f"Datasette summary replay stopped: {exc}{detail}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
