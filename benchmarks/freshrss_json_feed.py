"""Replay the fixed FreshRSS #9510 JSON Feed conversion through Synapse."""
import argparse
import asyncio
from builtins import ExceptionGroup
from datetime import timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from xml.etree import ElementTree as ET

from patchtrial.benchmark_verdict import SCHEMA, evaluate

CASE_ID = "freshrss-9510"
PINS = {"baseline": "6efe941e0f56822229af2dab619b14b64b3d8e09",
        "reference": "931fb4164018ddd955df61a97a43bc793e45c4a0"}
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FEED, ORACLE = "freshrss-9510.json", "freshrss-9510-oracle.xml"
FEED_SHA256 = "5e8f07dc24fe0a03013f9cda36fe4c7e4a70e296468c6021d65494365d44a16c"
ORACLE_SHA256 = "b36b8e0f39843f58181c9f0871b85c4b589e2830a64cf169ecbe13e4a79c38b9"
WRAPPER, PROFILE = "freshrss-9510.php", "kanboard-5376-offline.sb"
INPUTS = {FEED: FEED_SHA256, ORACLE: ORACLE_SHA256,
          WRAPPER: "918bd3b5e5de49b2225d25f113456edaa0db6d21450070b0dce09557e85ad765",
          PROFILE: "9365d3f8e4ea203745427b9c67a27817092fb103bd048ea79f991e6769a8e846"}
ARCHIVES = {
    "baseline": (225_280, "e477fd40ec9d908f45059c8645aa7f9e5940c23c1b932e112fb9bcece55fec04"),
    "reference": (235_520, "d6ab0bfe188cb2c8d19091234161d8a559b9a408efd49c9d48f5a0cd1f6ed901"),
}
PHP_BYTES = 23_488_960
PHP_SHA256 = "55b6f6965af86f65b1e0456549e6888d3cdf7e632a1a054ea050152e9dda1cbb"
GUIDS = ("fixture-audio-001", "fixture-text-002")
MEDIA = "{http://search.yahoo.com/mrss/}content"
RSS_LIMIT = 8192
CLI_TIMEOUT = 8


def _shape(node):
    """Keep element order, attributes and all non-layout XML text."""
    text, tail = node.text or "", node.tail or ""
    return [node.tag, node.attrib, "" if len(node) and not text.strip() else text,
            tail if tail.strip() else "", [_shape(child) for child in node]]


def _only(node, tag):
    matches = node.findall(tag)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {tag} in the FreshRSS output")
    return matches[0]


def observe(raw):
    if (not 0 < len(raw) <= RSS_LIMIT or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper()):
        raise ValueError("Expected a bounded RSS document without DTD declarations")
    try:
        root = ET.fromstring(raw.decode("utf-8"))
    except ET.ParseError as exc:
        raise ValueError("FreshRSS did not emit well-formed XML") from exc
    if root.tag != "rss" or root.attrib != {"version": "2.0"}:
        raise ValueError("Expected the stock RSS 2.0 envelope")
    channel = _only(root, "channel")
    entries = channel.findall("item")
    guids = tuple(_only(entry, "guid").text for entry in entries)
    if guids != GUIDS:
        raise ValueError("FreshRSS output does not match the two fixture GUIDs in order")

    # The stock template supplies a wall-clock channel date. Do not suppress item
    # timestamps, the no-attachment entry, or any other channel or item field.
    dates = [_only(channel, field) for field in ("pubDate", "lastBuildDate")]
    if any(len(node) or not node.text for node in dates):
        raise ValueError("Expected ordinary channel timestamps")
    rendered = [parsedate_to_datetime(node.text) for node in dates]
    # Separate date() calls in the stock template can straddle a second boundary.
    if (any(date.utcoffset() != timedelta(0) for date in rendered) or
            not timedelta(0) <= rendered[1] - rendered[0] <= timedelta(seconds=CLI_TIMEOUT)):
        raise ValueError("Expected nearby, ordered UTC channel timestamps")
    for node in dates:
        node.text = "<wall-clock>"

    audio = entries[0]
    media = audio.findall(MEDIA)
    if any(len(node) or node.text or (node.tail or "").strip() for node in media):
        raise ValueError("Expected empty Media RSS content elements")
    outcome = {"media_content": [dict(node.attrib) for node in media]}
    for node in media:
        audio.remove(node)
    shape = json.dumps(_shape(root), sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"entry_guids": list(guids), "rss_control_sha256": sha256(shape).hexdigest()}, outcome


def comparison(seed, oracle, baseline, reference):
    seed_digest = sha256(seed).hexdigest()
    if seed_digest != FEED_SHA256 or sha256(oracle).hexdigest() != ORACLE_SHA256:
        raise ValueError("FreshRSS fixture or direct oracle digest differs")
    control, old = observe(oracle)
    attachment = json.loads(seed)["items"][0]["attachments"][0]
    fixed = {"media_content": [{"url": attachment["url"], "type": attachment["mime_type"],
                               "length": str(attachment["size_in_bytes"])}]}
    builds = {}
    for role, raw in (("baseline", baseline), ("reference", reference)):
        actual_control, outcome = observe(raw)
        builds[role] = {"commit": PINS[role], "seed_sha256": seed_digest,
                        "control": actual_control, "outcome": outcome}
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": PINS["baseline"],
            "reference_commit": PINS["reference"], "seed_sha256": seed_digest,
            "expectations": {"control": control, "baseline": old, "fixed": fixed}, "builds": builds}


def _read_regular(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError(f"Expected a bounded regular FreshRSS input: {path.name}")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise ValueError(f"FreshRSS input changed while reading: {path.name}")
    return raw


def _stage_archive(archive, destination, role):
    size, expected = ARCHIVES[role]
    raw = _read_regular(archive, size)
    if len(raw) != size or sha256(raw).hexdigest() != expected:
        raise ValueError(f"FreshRSS {role} archive differs from the reviewed export")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as source:
        destination.mkdir(mode=0o700)
        source.extractall(destination, filter="data")
    return expected


def _validate_php(php):
    if (not os.access(php, os.X_OK) or
            sha256(_read_regular(php, PHP_BYTES)).hexdigest() != PHP_SHA256):
        raise ValueError("PHP executable differs from the reviewed native binary")
    return PHP_SHA256


def _run_php(command, work, env, seed):
    """Capture at most RSS_LIMIT bytes and reap the child on any failed step."""
    with TemporaryFile(dir=work) as fixture:
        fixture.write(seed)
        fixture.seek(0)
        with (subprocess.Popen(command, cwd=work, env=env, stdin=fixture, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True) as child,
              selectors.DefaultSelector() as ready):
            try:
                if child.stdout is None or child.stderr is None:
                    raise RuntimeError("FreshRSS conversion pipes are missing")
                ready.register(child.stdout, selectors.EVENT_READ, "stdout")
                ready.register(child.stderr, selectors.EVENT_READ, "stderr")
                raw = bytearray()
                deadline = monotonic() + CLI_TIMEOUT
                while ready.get_map():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("FreshRSS conversion exceeded its deadline")
                    for event, _ in ready.select(remaining):
                        # Unbuffered pipe reads never request more than the remaining allowance.
                        count = 1 if event.data == "stderr" else RSS_LIMIT + 1 - len(raw)
                        chunk = os.read(event.fd, count)
                        if not chunk:
                            ready.unregister(event.fileobj)
                        elif event.data == "stderr":
                            raise ValueError("FreshRSS conversion wrote stderr")
                        else:
                            raw.extend(chunk)
                            if len(raw) > RSS_LIMIT:
                                raise ValueError("FreshRSS conversion exceeded the output limit")
                code = child.wait(timeout=max(0, deadline - monotonic()))
                if code:
                    raise ValueError(f"FreshRSS conversion failed (exit {code})")
                return code, bytes(raw)
            finally:
                # Own only the group created above. Do not signal a reaped child.
                if child.returncode is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()


def _cli(call, role):
    step = f"convert-{role}"
    if (call.get("step") != step or call.get("tool") != "run_benchmark_step" or
            call.get("bridge_http") != 200):
        raise ValueError(f"Unexpected Synapse evidence for {role}")
    app = call.get("app")
    if (type(app) is not dict or app.keys() != {"method", "path", "status", "body"} or
            (app["method"], app["path"], app["status"]) != ("POST", "/fixture/convert-json-feed", 200)):
        raise ValueError(f"Unexpected converter bridge envelope for {role}")
    cli = app["body"]
    if (type(cli) is not dict or cli.keys() != {"transport", "exit_code", "stdout", "stdout_sha256"} or
            cli["transport"] != "local-php-cli" or type(cli["exit_code"]) is not int or cli["exit_code"] != 0 or
            type(cli["stdout"]) is not str or len(cli["stdout"]) > RSS_LIMIT):
        raise ValueError(f"Unexpected converter CLI observation for {role}")
    raw = cli["stdout"].encode("utf-8")
    if len(raw) > RSS_LIMIT or sha256(raw).hexdigest() != cli["stdout_sha256"]:
        raise ValueError(f"Converter stdout digest differs for {role}")
    return {"step": step, "tool": call["tool"], "bridge_http": call["bridge_http"], "cli": cli}, raw


def replay(archives, php, work):
    """Read two known source exports and run the same local fixture on each."""
    php_digest = _validate_php(php)
    inputs = {name: _read_regular(FIXTURES / name, RSS_LIMIT) for name in INPUTS}
    for name, expected in INPUTS.items():
        if sha256(inputs[name]).hexdigest() != expected:
            raise ValueError(f"FreshRSS input differs from the reviewed fixture: {name}")
    roots = {role: work / f"{role}-run" for role in PINS}
    digests = {}
    for role, root in roots.items():
        root.mkdir(mode=0o700)
        digests[role] = _stage_archive(archives / f"{role}.tar", root / role, role)
        for name in (WRAPPER, PROFILE):
            (root / name).write_bytes(inputs[name])
        for name in ("home", "tmp", "data"):
            (root / name).mkdir(mode=0o700)

    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    def convert(role):
        root = roots[role]
        data = root / "data"
        env = {"PATH": os.defpath, "HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
               "LC_ALL": "C", "TZ": "UTC", "DATA_PATH": str(data)}
        command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={root}", "-f", str(root / PROFILE),
                   "/usr/bin/arch", "-arm64", str(php), "-n", "-d", "date.timezone=UTC",
                   "-d", "display_errors=stderr", "-d", "error_reporting=-1", "-d", "log_errors=0",
                   "-d", "memory_limit=32M", "-d", "max_execution_time=5", "-d", "allow_url_fopen=0",
                   "-d", "allow_url_include=0", "-d", "ffi.enable=false", "-d", "disable_functions=openlog,syslog",
                   "-d", f"open_basedir={root}", str(root / WRAPPER), role]
        code, raw = _run_php(command, root, env, inputs[FEED])
        if any(data.iterdir()):
            raise ValueError(f"FreshRSS {role} converter unexpectedly wrote local state")
        cli = {"transport": "local-php-cli", "exit_code": code, "stdout": raw.decode("utf-8"),
               "stdout_sha256": sha256(raw).hexdigest()}
        # Internal bridge envelope only; never publish this placeholder as application HTTP.
        return AppResponse("POST", "/fixture/convert-json-feed", 200, cli)

    captured = asyncio.run(capture_steps({f"convert-{role}": lambda role=role: convert(role) for role in PINS}, work))
    captures, outputs = {}, {}
    for role, observed in zip(PINS, captured, strict=True):
        call, outputs[role] = _cli(observed, role)
        captures[role] = {"source_archive_sha256": digests[role], "calls": [call]}
    packet = comparison(inputs[FEED], inputs[ORACLE], **outputs)
    return {"schema": "patchtrial-freshrss-json-feed-cli-capture/v1", "case_id": CASE_ID,
            "php_binary_sha256": php_digest, "fixture_inputs": INPUTS,
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True, help="Directory holding the two reviewed tar exports")
    parser.add_argument("--php", type=Path, required=True, help="Path to the pinned macOS arm64 PHP binary")
    parser.add_argument("--scratch", type=Path, required=True, help="Existing private scratch directory")
    args = parser.parse_args(argv)
    try:
        archives, php, scratch = (path.resolve(strict=True) for path in (args.archive_dir, args.php, args.scratch))
        info = scratch.stat()
        if (not archives.is_dir() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                info.st_mode & 0o077):
            raise ValueError("Expected reviewed archives and owner-only scratch")
        with TemporaryDirectory(prefix="patchtrial-freshrss-json-feed-", dir=scratch) as folder:
            evidence = replay(archives, php, Path(folder))
    except KeyboardInterrupt:
        print("FreshRSS JSON Feed replay interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError, ExceptionGroup) as exc:
        cause = f": {exc.__cause__}" if exc.__cause__ is not None else ""
        print(f"FreshRSS JSON Feed replay stopped: {exc}{cause}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
