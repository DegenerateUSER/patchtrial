"""Pinned Datasette #512 / #2985 evaluation; never accepts arbitrary PR source."""
from hashlib import sha256
from html.parser import HTMLParser
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from uuid import uuid4

from .benchmark_verdict import _hex, loads_evidence_json
from .pr_datasette import _pinned, _tree
from .pr_heldout_support import ABOUT, ABOUT_URL, FIXTURES, LICENSE, LICENSE_URL, SOURCE
from .pr_synapse import CLI_SHA256, HELDOUT_CASE as CASE, _sandbox, _wire

BASE = ("7deb302aea0f91442fc3a7bddd485a97d79332cf",
        "3cecf92a5509824160eface202e043ec14abd3e0c29ec78e25c787c04d8e081b",
        "e3eb9818fb815e3689d6e6126ca420bb48a52f399bb26041564d996d6a76f896")
PINS = {"base": BASE, "noop": BASE,
        "fix": ("cf113a59850862125b86ce1a58c117aa21341e07",
                "93114ce6c8ef880e9ffa00b4540119d43dae6ad2a8340868c2417ce8c84020ae",
                "9a1d1f8496e6ba0d23c17e09575e6f6ebcd4a8da87b56e1e92d069e857d15b2c")}
FIXTURE_SHA = sha256(_wire({"database": "fresh in-memory SQLite", "path": "/", "metadata": FIXTURES})).hexdigest()
SUPPORT = Path(__file__).resolve().with_name("pr_heldout_support.py")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")


def _visible(about=False, source=False, license_=False):
    return {"http_status": 200, "about_text": about, "about_link": about, "source_text": source,
            "license_text": license_, "license_link": license_}


def _expectations():
    return {"baseline": _visible(), "fixed": _visible(about=True), "control": {
        "source_and_about": _visible(about=True, source=True), "license_only": _visible(license_=True),
        "empty": _visible(),
    }}


def review_description(candidate):
    if candidate not in ("fix", "noop"):
        raise ValueError("Choose the pinned upstream fix or same-tree no-op")
    return {"case_id": CASE, "candidate": candidate, "baseline_commit": BASE[0],
            "reference_commit": PINS[candidate][0], "baseline_archive_sha256": BASE[1],
            "candidate_archive_sha256": PINS[candidate][1], "fixture_sha256": FIXTURE_SHA,
            "assertions": _expectations(), "execution_scope": {"tool": "capture_about_footer",
                "steps": ["base", candidate], "operation": "Inspect attribution in the main Datasette page content."},
            "worker": {"kind": "macos-arm64-seatbelt-local", "image_id": None,
                       "schema": "patchtrial-pr-datasette-512/v1", "synapse_cli_sha256": CLI_SHA256}}


class _Content(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sections = 0
        self.depth = 0
        self.text = []
        self.links = []
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "section":
            if self.depth:
                self.depth += 1
            elif "content" in (fields.get("class") or "").split():
                self.sections += 1
                self.depth = 1
        if self.depth and tag == "a":
            self.anchor = fields.get("href"), []

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            href, text = self.anchor
            self.links.append((href, " ".join("".join(text).split())))
            self.anchor = None
        if tag == "section" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.text.append(data)
            if self.anchor is not None:
                self.anchor[1].append(data)


def observations(reply):
    if (type(reply) is not dict or set(reply) != {"path", "status", "content_type", "body"}
            or reply["path"] != "/" or type(reply["status"]) is not int or not 100 <= reply["status"] <= 599
            or type(reply["content_type"]) is not str or type(reply["body"]) is not str
            or len(reply["body"].encode("utf-8")) > 32_768):
        raise ValueError("Invalid Datasette footer response")
    status = reply["status"]
    if status != 200:
        return {**_visible(), "http_status": status}
    if reply["content_type"].split(";", 1)[0].strip().lower() != "text/html":
        raise ValueError("Expected rendered HTML")
    content = _Content()
    content.feed(reply["body"])
    content.close()
    if content.sections != 1 or content.depth or content.anchor is not None:
        raise ValueError("Expected exactly one complete main content section")
    text = " ".join(" ".join(content.text).split())
    return {"http_status": status, "about_text": ABOUT in text, "about_link": (ABOUT_URL, ABOUT) in content.links,
            "source_text": SOURCE in text, "license_text": LICENSE in text,
            "license_link": (LICENSE_URL, LICENSE) in content.links}


def _stage(inputs, runtime, role):
    root = runtime / role
    root.mkdir()
    src, tmp = root / "source", root / "tmp"
    src.mkdir()
    tmp.mkdir()
    _, archive, tree = PINS[role]
    raw = _pinned(inputs / CASE / f"source-{role}.tar", archive, 3_000_000)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        members = tar.getmembers()
        if (len(members) > 512 or len({item.name for item in members}) != len(members)
                or any(not (item.isfile() or item.isdir()) or item.name.split("/", 1)[0] != "datasette"
                       for item in members)):
            raise ValueError("Invalid reviewed Datasette footer archive")
        tar.extractall(src, members=members, filter="data")
    if _tree(src) != tree:
        raise ValueError("Datasette footer source tree pin mismatch")
    return root, src, tmp


def _capture(staged, role):
    root, src, tmp = staged
    commit, archive, tree = PINS[role]
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(root), "TMPDIR": str(tmp),
           "DATASETTE_LOAD_PLUGINS": ""}
    command = [*_sandbox(tmp), sys.executable, "-I", "-B", str(SUPPORT), str(src)]
    with (root / "app.stderr").open("xb") as err, subprocess.Popen(command, cwd=root,
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err) as child:
        try:
            stdout, _ = child.communicate(timeout=23)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate(timeout=3)
            raise
        if child.returncode != 0 or not 0 < len(stdout) <= 200_000:
            raise RuntimeError("The reviewed Datasette footer process failed")
    if _tree(src) != tree or any(tmp.iterdir()):
        raise ValueError("The Datasette source or scratch changed during the footer probe")
    result = loads_evidence_json(stdout)
    if type(result) is not dict or set(result) != {"runtime", "responses"}:
        raise ValueError("Invalid Datasette footer capture")
    return {**result, "role": role, "commit": commit, "archive_sha256": archive, "source_tree_sha256": tree,
            "fixture_sha256": FIXTURE_SHA, "process_id": child.pid, "run_id": uuid4().hex}


def capture_pair(inputs, runtime, candidate, *, stop=None):
    review_description(candidate)
    roles = ("base", candidate)
    staged = [_stage(inputs, runtime, role) for role in roles]
    captures = []
    for role, paths in zip(roles, staged, strict=True):
        if stop is not None and stop.is_set():
            raise RuntimeError("The replay was cancelled")
        captures.append(_capture(paths, role))
    return captures


def compare_captures(candidate, captures):
    review = review_description(candidate)
    if type(captures) is not list or len(captures) != 2:
        raise ValueError("Expected two independent Datasette footer captures")
    builds = {}
    for role, label, item in zip(("base", candidate), ("baseline", "reference"), captures, strict=True):
        if (type(item) is not dict or set(item) != {"role", "commit", "archive_sha256", "source_tree_sha256",
                "fixture_sha256", "process_id", "run_id", "runtime", "responses"}
                or item["role"] != role or (item["commit"], item["archive_sha256"], item["source_tree_sha256"]) != PINS[role]
                or item["fixture_sha256"] != FIXTURE_SHA or type(item["process_id"]) is not int
                or item["process_id"] <= 0 or not _hex(item["run_id"], 32)):
            raise ValueError("Datasette footer evidence does not match its reviewed pins")
        runtime, responses = item["runtime"], item["responses"]
        if (type(runtime) is not dict or set(runtime) != {"system", "machine", "python", "sqlite"}
                or (runtime["system"], runtime["machine"]) != ("Darwin", "arm64")
                or any(type(runtime[key]) is not str or not VERSION.fullmatch(runtime[key]) for key in ("python", "sqlite"))
                or not runtime["python"].startswith("3.14.")
                or type(responses) is not dict or responses.keys() != FIXTURES.keys()):
            raise ValueError("Unexpected Datasette platform, dependencies, or fixtures")
        observed = {key: observations(reply) for key, reply in responses.items()}
        builds[label] = {"commit": item["commit"], "outcome": observed.pop("about_only"), "control": observed}
    if any(captures[0][key] == captures[1][key] for key in ("process_id", "run_id")):
        raise ValueError("The two captures must come from independent app processes")
    if captures[0]["runtime"] != captures[1]["runtime"]:
        raise ValueError("The two app processes must use the same reviewed platform")
    expected = review["assertions"]
    base, reference = builds["baseline"], builds["reference"]
    checks = {"provenance_matches": True,
              "baseline_control_matches": base["control"] == expected["control"],
              "reference_control_matches": reference["control"] == expected["control"],
              "baseline_reproduces": base["outcome"] == expected["baseline"],
              "reference_matches": candidate == "fix" and reference["outcome"] == expected["fixed"]}
    if not (checks["baseline_control_matches"] and checks["reference_control_matches"]):
        reason = "CONTROL_MISMATCH"
    elif not checks["baseline_reproduces"]:
        reason = "EXPECTED_FAILURE_NOT_REPRODUCED"
    elif candidate == "noop":
        # Keep the existing receipt reason only when the no-op reproduces the pinned baseline.
        reason = ("REFERENCE_OUTCOME_MISMATCH" if reference["outcome"] == expected["baseline"]
                  else "NOOP_BASELINE_OUTCOME_MISMATCH")
    elif not checks["reference_matches"]:
        reason = "REFERENCE_OUTCOME_MISMATCH"
    else:
        reason = "REFERENCE_RESTORED_EXPECTED_OUTCOME"
    return {"verdict": "VERIFIED" if all(checks.values()) else "HOLD", "reason": reason, "checks": checks}, {
        "schema": "patchtrial-datasette-footer-comparison/v1", "case_id": CASE,
        "baseline_commit": base["commit"], "reference_commit": reference["commit"],
        "expectations": expected, "builds": builds,
    }
