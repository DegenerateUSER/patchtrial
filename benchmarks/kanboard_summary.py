"""Replay the fixed Kanboard time-summary fixture through the local Synapse bridge."""
import argparse
import asyncio
from builtins import ExceptionGroup
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic
from xml.etree import ElementTree as ET

from benchmarks.kanboard import read_regular
from patchtrial.benchmark_verdict import SCHEMA, evaluate

CASE_ID = "kanboard-7927ea8"
PINS = {
    "baseline": "63bd9f1bb6e9b460e189592c80f014d5ea772217",
    "reference": "7927ea8a88d9f714de0b61ccf4732625b15df599",
}
ARCHIVE_BYTES = 81_920
ARCHIVES = {
    "baseline": "1fea2d42c09a14bcd715c990c9cb0922aa8750719b7f9d170f1abe3cfc5b9164",
    "reference": "b026427fbceee45847a130bf3ad44b0e398be47029ff6b0720df9a4910a1658f",
}
SEED, WRAPPER, PROFILE = "tasks.sqlite3", "render-summary.php", "kanboard-5376-offline.sb"
SEED_SHA256 = "fffe459b8636c9a5fb3a0ea6094341fa2f5e2c0db4ddcafe8d8be6585147c4d0"
FILES = {
    SEED: (8192, SEED_SHA256),
    WRAPPER: (1921, "773cf07dcaff3de51d95c2c89cd953f02b38e9ef53debd294a9bf07a8874f78b"),
    PROFILE: (133, "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846"),
}
PHP_BYTES = 23_488_960
PHP_SHA256 = "55b6f6965af86f65b1e0456549e6888d3cdf7e632a1a054ea050152e9dda1cbb"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ROUTE = "/fixture/render-time-summary"
HTML_LIMIT, STDERR_LIMIT, CLI_TIMEOUT = 8192, 1200, 8
VALUE = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4})? hours")


def _shape(node, tag, attrs, children, text=""):
    if (node.tag != tag or node.attrib != attrs or len(node) != children or
            (node.text or "").strip() != text or (node.tail or "").strip()):
        raise ValueError(f"Unexpected Kanboard summary {tag}")


def observe(raw):
    """Extract the values only from the expected two stock summary panels."""
    if not 0 < len(raw) <= HTML_LIMIT or any(token in raw for token in (b"<!", b"<?", b"\0")):
        raise ValueError("Expected bounded Kanboard markup without declarations")
    try:
        root = ET.fromstring(raw.decode("ascii"))
    except ET.ParseError as exc:
        raise ValueError("Kanboard did not emit well-formed summary markup") from exc
    _shape(root, "main", {}, 2)
    panels = []
    for section, ident in zip(root, ("101", "102"), strict=True):
        _shape(section, "section", {"data-task-id": ident}, 2)
        header, panel = section
        _shape(header, "div", {"class": "page-header"}, 1)
        _shape(header[0], "h2", {}, 0, "Time tracking")
        _shape(panel, "div", {"class": "panel"}, 1)
        _shape(panel[0], "ul", {}, 3)
        values = {}
        for entry, label in zip(panel[0], ("Estimate", "Spent", "Remaining"), strict=True):
            _shape(entry, "li", {}, 1, label + ":")
            number = entry[0]
            value = (number.text or "") + (number.tail or "")
            if number.tag != "strong" or number.attrib or len(number) or not VALUE.fullmatch(value):
                raise ValueError(f"Unexpected Kanboard {label} value")
            values[label.lower()] = value
        panels.append(values)
    return {"estimate": panels[0].pop("estimate"), "other_task": panels[1]}, panels[0]


def comparison(seed_sha256, baseline, reference):
    if seed_sha256 != SEED_SHA256:
        raise ValueError("Kanboard comparison does not use the reviewed SQLite seed")
    # Expected text is from the independent SQLite/Decimal and stock-markup check.
    expected = {
        "control": {"estimate": "4 hours", "other_task": {"estimate": "6 hours", "spent": "1.25 hours",
                                                          "remaining": "4.75 hours"}},
        "baseline": {"spent": "1.236 hours", "remaining": "2.764 hours"},
        "fixed": {"spent": "1.24 hours", "remaining": "2.76 hours"},
    }
    builds = {}
    for role, raw in zip(PINS, (baseline, reference), strict=True):
        control, outcome = observe(raw)
        builds[role] = {"commit": PINS[role], "seed_sha256": seed_sha256, "control": control, "outcome": outcome}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": PINS["baseline"],
            "reference_commit": PINS["reference"], "seed_sha256": seed_sha256,
            "expectations": expected, "builds": builds}


def _pinned(path, size, digest, label):
    raw = read_regular(path, size)
    if len(raw) != size or sha256(raw).hexdigest() != digest:
        raise ValueError(f"Kanboard input differs from the reviewed {label}")
    return raw


def stage_archive(archive, destination, role):
    raw = _pinned(archive, ARCHIVE_BYTES, ARCHIVES[role], f"archive for {role}")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as source:
        destination.mkdir(mode=0o700)
        source.extractall(destination, filter="data")
    return ARCHIVES[role]


def _db_digest(path):
    if any(path.with_name(path.name + suffix).exists(follow_symlinks=False) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("Unexpected SQLite sidecar for the read-only summary fixture")
    _pinned(path, *FILES[SEED], "SQLite seed")
    return SEED_SHA256


def _run_php(php, root):
    command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={root}", "-f", str(root / PROFILE),
               "/usr/bin/arch", "-arm64", str(php), "-n", "-d", "date.timezone=UTC",
               "-d", "display_errors=stderr", "-d", "error_reporting=-1", "-d", "log_errors=0",
               "-d", "memory_limit=32M", "-d", "max_execution_time=5", "-d", "allow_url_fopen=0",
               "-d", "allow_url_include=0", "-d", "ffi.enable=false", "-d", f"open_basedir={root}", str(root / WRAPPER)]
    env = {"PATH": os.defpath, "HOME": str(root), "TMPDIR": str(root), "LC_ALL": "C", "TZ": "UTC"}
    with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as child:
        try:
            with selectors.DefaultSelector() as ready:
                if child.stdout is None or child.stderr is None:
                    raise RuntimeError("Kanboard PHP pipes are missing")
                output, errors = bytearray(), bytearray()
                ready.register(child.stdout, selectors.EVENT_READ, (output, HTML_LIMIT))
                ready.register(child.stderr, selectors.EVENT_READ, (errors, STDERR_LIMIT))
                deadline = monotonic() + CLI_TIMEOUT
                while ready.get_map():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Kanboard summary render timed out")
                    for event, _ in ready.select(remaining):
                        data, limit = event.data
                        chunk = os.read(event.fd, limit + 1 - len(data))
                        if not chunk:
                            ready.unregister(event.fileobj)
                        else:
                            data.extend(chunk)
                            if len(data) > limit:
                                raise ValueError("Kanboard render stream exceeded its size limit")
                code = child.wait(timeout=max(0, deadline - monotonic()))
                if code != 0 or errors:
                    raise ValueError(f"Kanboard PHP exited {code}; stderr: {errors.decode('utf-8', 'replace')}")
                return code, bytes(output), errors.decode("utf-8")
        finally:
            if child.returncode is None:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()


def capture_record(call, role):
    step = f"render-{role}"
    if (role not in PINS or call.get("step") != step or call.get("tool") != "run_benchmark_step" or
            type(call.get("bridge_http")) is not int or call["bridge_http"] != 200):
        raise ValueError(f"Unexpected Kanboard Synapse observation for {role}")
    envelope = call.get("app")
    if (type(envelope) is not dict or envelope.keys() != {"method", "path", "status", "body"} or
            (envelope["method"], envelope["path"], envelope["status"]) != ("POST", ROUTE, 200) or
            type(envelope["status"]) is not int):
        raise ValueError(f"Unexpected Kanboard bridge envelope for {role}")
    cli = envelope["body"]
    if (type(cli) is not dict or cli.keys() != {"transport", "exit_code", "stdout", "stderr", "stdout_sha256",
                                              "database_before_sha256", "database_after_sha256"} or
            cli["transport"] != "local-php-cli" or type(cli["exit_code"]) is not int or cli["exit_code"] != 0 or
            cli["stderr"] != "" or type(cli["stdout"]) is not str or not 0 < len(cli["stdout"]) <= HTML_LIMIT or
            cli["database_before_sha256"] != SEED_SHA256 or cli["database_after_sha256"] != SEED_SHA256):
        raise ValueError(f"Unexpected Kanboard PHP observation for {role}")
    raw = cli["stdout"].encode("ascii")
    if sha256(raw).hexdigest() != cli["stdout_sha256"]:
        raise ValueError(f"Kanboard stdout digest differs for {role}")
    return {"step": step, "tool": call["tool"], "bridge_http": call["bridge_http"], "cli": cli}, raw


def replay(inputs, php, work):
    if not os.access(php, os.X_OK):
        raise ValueError("Expected the reviewed executable PHP binary")
    _pinned(php, PHP_BYTES, PHP_SHA256, "native PHP binary")
    staged = {name: _pinned((FIXTURES if name == PROFILE else inputs) / name, *pin, name)
              for name, pin in FILES.items()}
    roots, digests = {}, {}
    for role in PINS:
        root = roots[role] = work / f"{role}-run"
        root.mkdir(mode=0o700)
        digests[role] = stage_archive(inputs / f"{role}.tar", root / "source", role)
        for name, raw in staged.items():
            (root / name).write_bytes(raw)
        (root / SEED).chmod(0o400)

    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    def render(role):
        root = roots[role]
        before = _db_digest(root / SEED)
        status, raw, stderr = _run_php(php, root)
        after = _db_digest(root / SEED)
        # This envelope is internal transport, never a Kanboard HTTP response.
        return AppResponse("POST", ROUTE, 200, {
            "transport": "local-php-cli", "exit_code": status, "stdout": raw.decode("ascii"), "stderr": stderr,
            "stdout_sha256": sha256(raw).hexdigest(), "database_before_sha256": before, "database_after_sha256": after,
        })

    calls = asyncio.run(capture_steps({f"render-{role}": lambda role=role: render(role) for role in PINS}, work))
    captures, outputs = {}, {}
    for role, call in zip(PINS, calls, strict=True):
        observation, outputs[role] = capture_record(call, role)
        captures[role] = {"source_archive_sha256": digests[role], "calls": [observation]}
    _db_digest(inputs / SEED)
    packet = comparison(SEED_SHA256, **outputs)
    return {"schema": "patchtrial-kanboard-time-summary-cli-capture/v1", "case_id": CASE_ID,
            "php_binary_sha256": PHP_SHA256, "fixture_inputs": {name: pin[1] for name, pin in FILES.items()},
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True, help="Directory with the reviewed exports, PHP wrapper and SQLite seed")
    parser.add_argument("--php", type=Path, required=True, help="Pinned macOS arm64 PHP executable")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing owner-only scratch directory")
    args = parser.parse_args(argv)
    try:
        inputs, php, scratch = (path.resolve(strict=True) for path in (args.inputs, args.php, args.scratch))
        info = scratch.stat()
        if not inputs.is_dir() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected reviewed local inputs and owner-only scratch")
        with TemporaryDirectory(prefix="patchtrial-kanboard-summary-", dir=scratch) as path:
            evidence = replay(inputs, php, Path(path))
    except KeyboardInterrupt:
        print("Kanboard summary replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError, ExceptionGroup) as exc:
        detail = f": {exc.__cause__}" if exc.__cause__ is not None else ""
        print(f"Kanboard summary replay stopped: {exc}{detail}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
