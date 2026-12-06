"""Review and replay only the authenticated synthetic Linkding #1100 GET."""
from argparse import ArgumentParser
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from hmac import compare_digest
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from oracle import snapshot
from rules import (BUNDLES, BUILDS, CASE, FILES, MODES, PATCHTRIAL, PROFILE, REQ, SCOPE, UPSTREAM,
                   VERSIONS, digest, http_row, project, require, review_check, verdict)
import synapse
from verify import SCHEMA, file_digests, load

HERE = Path(__file__).resolve().parent
OWNER = "patchtrial-linkding-1100"
MAX_BODY = 65_536


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def save(path, value):
    raw = encode(value)
    with path.open("xb") as out:
        out.write(raw)
    return sha256(raw).hexdigest()


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def source_pins(root):
    git = root / "git-runtime/usr"
    env = os.environ | {"GIT_EXEC_PATH": str(git / "lib/git-core"), "LD_LIBRARY_PATH": str(git / "lib/aarch64-linux-gnu"),
                        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}

    def run(source, *args):
        return subprocess.run([git / "bin/git", "-C", source, *args], env=env, capture_output=True,
                              check=True, timeout=8, text=True).stdout.strip()

    paths = {"base": root / "upstream-base", "landed": root / "upstream"}
    patchtrial = root / "patchtrial"
    for path, pins in [(patchtrial, PATCHTRIAL), *((path, BUILDS[key]) for key, path in paths.items())]:
        require(run(path, "rev-parse", "HEAD", "HEAD^{tree}").splitlines() == pins, "Source commit or tree changed")
        args = ("-uno",) if path == patchtrial else ("--untracked-files=all",)
        require(not run(path, "status", "--porcelain", *args), "Pinned tracked sources must remain clean")
        if path != patchtrial:
            require(run(path, "config", "--local", "--get", "remote.origin.url") == UPSTREAM
                    and sha(path / "requirements.txt") == REQ, "Wrong upstream origin or dependency inputs")
    require(run(paths["landed"], "show", "-s", "--format=%P", "HEAD") ==
            BUILDS["base"][0], "Landed commit does not have the pinned sole parent")
    return paths


class App:
    def __init__(self, work, ready):
        self.directory = work
        self.routes = ready["routes"]
        self.port = ready["port"]
        self.token = ready["token"]
        self.database = work / "data/db.sqlite3"
        self.before = snapshot(self.database, OWNER)
        self.sha_before = sha(self.database)

    def get(self, path):
        require(path in (PROFILE, BUNDLES), "Outside fixed read allowlist")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            conn.request("GET", path, headers={"Authorization": f"Token {self.token}", "Accept": "application/json"})
            response = conn.getresponse()
            raw = response.read(MAX_BODY + 1)
            require(len(raw) <= MAX_BODY, "Upstream response over byte limit")
            body = json.loads(raw) if response.status == 200 else None
            return {"status": response.status, "body": body}
        finally:
            conn.close()

    def trace(self):
        path = self.directory / "upstream-dispatch.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def evidence(self, bundle=None):
        return {"resolved": self.routes, "bundle": bundle, "trace": self.trace(),
                "oracle_before": self.before, "oracle_after": snapshot(self.database, OWNER),
                "db_before_sha256": self.sha_before, "db_after_sha256": sha(self.database)}


@contextmanager
def app(root, source, work):
    work.mkdir()
    py = root / "linkding-runtime.YX3wFt/venv/bin/python"
    with (work / "app.log").open("wb") as log:
        proc = subprocess.Popen([py, "-I", "-B", HERE / "app.py", source, HERE / "fixture.json", work],
                                cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = monotonic() + 20
            ready = work / "ready.json"
            while not ready.is_file():
                if proc.poll() is not None or monotonic() >= deadline:
                    raise RuntimeError(f"Linkding check/migrate/startup failed: {(work / 'app.log').read_text()[-3800:]}")
                sleep(0.05)
            state = json.loads(ready.read_bytes())
            require(state["versions"] == VERSIONS, "Wrong local application dependency versions")
            yield App(work, state)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def control(target):
    profile = target.get(PROFILE)
    require(profile["status"] == 200 and isinstance(profile["body"], dict) and "theme" in profile["body"],
            "Authenticated profile control did not pass")


@contextmanager
def bridge(target):
    armed = Event()
    claim = Lock()
    observed, captures = [], []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            with claim:
                allowed = self.path == BUNDLES and armed.is_set()
                if allowed:
                    # Claim before forwarding; no tool input sets URL, path or token.
                    armed.clear()
            if not allowed:
                self.send_error(403)
                return
            capture = target.get(BUNDLES)
            observed.append(http_row(BUNDLES, capture["status"]))
            captures.append(capture)
            raw = encode(capture["body"])
            self.send_response(capture["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", armed, observed, captures
        finally:
            server.shutdown()
            worker.join()


async def discover(node, ram, directory, selected):
    directory.mkdir()
    entry = synapse.build(node, ram, directory, selected)
    async with synapse.session(entry) as client:
        return await synapse.list_catalog(client, entry, selected)


async def prepare(root, node, ram, work, paths, output):
    output.mkdir(mode=0o700)
    routes, cats = {}, {}
    for key, rev in (("base", "A"), ("landed", "B")):
        with app(root, paths[key], work / key) as target:
            routes[key] = target.routes
            cats[rev] = await discover(node, ram, work / f"discover-{rev}", project(target.routes))
            require(not target.trace(), "Review unexpectedly dispatched an app request")
    common = {"case_id": CASE, "scope": SCOPE, "upstream": UPSTREAM, "patchtrial": PATCHTRIAL,
              "builds": BUILDS, "requirements_sha256": REQ, "versions": VERSIONS,
              "files": file_digests(HERE, FILES), "resolved": routes, "catalogs": cats,
              "operation": {"method": "GET", "path": BUNDLES, "authentication": "synthetic DRF token", "arguments": {}}}
    for mode, (candidate, rev) in MODES.items():
        review = common | {"mode": mode, "candidate": candidate, "approved_revision": rev}
        review_check(review)
        checksum = digest(review)
        save(output / f"{mode}-proposal.json", {"review": review, "review_sha256": checksum})
        print(f"{mode}: --reviewed-sha256 {checksum}")


async def replay(root, node, ram, work, outer, paths, review):
    mode = review["mode"]
    a, b = (review["catalogs"][rev] for rev in ("A", "B"))
    approved = review["catalogs"][review["approved_revision"]]
    evidence = {"namespace": {"outer": outer, "inner": os.readlink("/proc/self/ns/net"),
                              "architecture": os.uname().machine, "interface": "lo", "defaults": []},
                "baseline": None, "pinned_old": None, "call": None}
    if mode != "stale":
        with app(root, paths["base"], work / "baseline") as base:
            require(await discover(node, ram, work / "baseline-catalog", project(base.routes)) == a,
                    "Base MCP catalog no longer matches catalog A")
            control(base)
            evidence["baseline"] = base.evidence(base.get(BUNDLES))
    with app(root, paths[review["candidate"]], work / "candidate") as target:
        selected = project(target.routes)
        if mode == "fix":
            # Same landed tree, same fixture, same real generator, but project only GETs visible on the base.
            old = await discover(node, ram, work / "old", project(target.routes, project(evidence["baseline"]["resolved"])))
            require(old == a and not any(t["name"] == "list_bundles" for t in old["catalog"]["tools"]) and not target.trace(),
                    "Pinned-old catalog is not the authentic pre-existing projection")
            evidence["pinned_old"] = {"catalog": old, "trace_before": [], "trace_after": target.trace(), "mcp_calls": 0,
                                      "status": "HOLD", "reason": "BUNDLE_TOOL_NOT_DISCOVERED"}
        entry = synapse.build(node, ram, work, selected)
        bundle = None
        with bridge(target) as (url, armed, trace, captures):
            async with synapse.session(entry, url) as client:
                live = evidence["live_catalog"] = await synapse.list_catalog(client, entry, selected)
                if live != approved:
                    require(mode == "stale" and live == b and approved == a and not target.trace(),
                            "Catalog mismatch: dispatch refused")
                    evidence["gate"] = "STALE_SYNAPSE_CATALOG"
                else:
                    require(mode != "stale", "Stale run unexpectedly matched; dispatch refused")
                    evidence["gate"] = "APPROVED"
                    control(target)
                    if mode == "fix":
                        armed.set()
                        try:
                            result = await client.call_tool("list_bundles", {})
                        finally:
                            armed.clear()
                        require(len(trace) == len(captures) == 1 and not result.isError, "Generated MCP did not make one successful GET")
                        returned = result.structuredContent
                        if returned is None:
                            require(len(result.content) == 1 and result.content[0].type == "text", "Missing MCP response data")
                            returned = json.loads(result.content[0].text)
                        bundle = captures[0]
                        evidence["call"] = {"tool": "list_bundles", "arguments": {}, "is_error": bool(result.isError),
                                            "catalog_sha256": live["catalog_sha256"], "bridge_trace": trace, "returned": returned}
                    else:
                        bundle = target.get(BUNDLES)
        evidence["candidate"] = target.evidence(bundle)
    return evidence


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("root", "ram", "work"):
        parser.add_argument(name, type=Path)
    parser.add_argument("outer")
    parser.add_argument("--node", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    review_cmd = commands.add_parser("review")
    review_cmd.add_argument("output", type=Path)
    run_cmd = commands.add_parser("run")
    run_cmd.add_argument("--proposal", type=Path, required=True)
    run_cmd.add_argument("--reviewed-sha256", required=True)
    run_cmd.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    require(args.outer != os.readlink("/proc/self/ns/net") and os.uname().machine == "aarch64",
            "Must run in the isolated Linux arm64 namespace")
    paths = source_pins(args.root)
    if args.command == "review":
        asyncio.run(prepare(args.root, args.node, args.ram, args.work, paths, args.output))
        return 0
    require(not args.receipt.exists() and not args.receipt.is_symlink(), "Receipt path already exists")
    _, proposal = load(args.proposal)
    require(proposal.keys() == {"review", "review_sha256"}, "Not an unchanged local proposal")
    review = proposal["review"]
    review_check(review)
    reviewed = digest(review)
    require(compare_digest(reviewed, proposal["review_sha256"]) and compare_digest(reviewed, args.reviewed_sha256)
            and file_digests(HERE, FILES) == review["files"], "Explicit approval does not match reviewed scope and bytes")
    started = now()
    approval = {"kind": "local-cli", "proposal_sha256": reviewed, "approved_at": started}
    approval["approval_sha256"] = digest(approval)
    evidence = asyncio.run(replay(args.root, args.node, args.ram, args.work, args.outer, paths, review))
    result = verdict(review, evidence)
    run_id = uuid4().hex
    checksum = save(args.receipt, {"schema": SCHEMA, "scope": SCOPE, "run_id": run_id, "case_id": CASE,
        "review": review, "approval": approval, "started_at": started, "finished_at": now(),
        "evidence": evidence, "result": result})
    print(json.dumps({"mode": review["mode"], "run_id": run_id, "receipt_sha256": checksum, **result}, sort_keys=True))
    return 0 if result["status"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
