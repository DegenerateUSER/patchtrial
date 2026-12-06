"""Replay ordered, trusted fixture operations through one generated MCP tool.

The loopback bridge only dispatches in-process callbacks supplied by the caller.
It is not an HTTP proxy, a job runner for arbitrary input, or host isolation.
Callbacks must be time-bounded and may touch only the disposable fixture.
"""
import asyncio
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from socket import AF_UNIX
from socketserver import TCPServer
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import perf_counter_ns
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .engine import call_observed
from .sandbox import ROOT, python_child_environment


ARTIFACT = ROOT / "generated" / "benchmark_step_server.py"
ARTIFACT_SHA256 = "b2bd954f1a041303bcbb40778baf283a7b755ce64e014c86fafb13be47fbb935"
SYNAPSE_VERSION = "0.1.9"
TOOL = "run_benchmark_step"
KANBOARD_TOOL = "move_task_and_capture_estimate"
KANBOARD_MOVE_PATH = "/kanboard/tasks/1/move/2/capture-estimate"
MAX_STEPS = 12
MAX_OBSERVATION_BYTES = 65_536
STEP_ID = re.compile(r"[a-z][a-z0-9-]{0,47}")


def _wire(obj):
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def kanboard_move_arguments():
    return {"task_id": 1, "column_id": 2}


@dataclass(frozen=True)
class AppResponse:
    method: str
    path: str
    status: int
    body: dict

    def encode(self):
        if (self.method not in ("GET", "POST") or not isinstance(self.path, str) or
                not self.path.startswith("/") or self.path.startswith("//") or
                not self.path.isascii() or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in self.path) or
                type(self.status) is not int or not 200 <= self.status <= 599 or type(self.body) is not dict):
            raise ValueError("Invalid app operation observation")
        body = _wire({"method": self.method, "path": self.path, "status": self.status, "body": self.body})
        if len(body) > MAX_OBSERVATION_BYTES:
            raise ValueError("App observation exceeds the capture limit")
        return body


Operation = Callable[[], AppResponse]


class _Bridge(ThreadingHTTPServer):
    # Every supported callback is bounded. Join handlers before the caller
    # deletes fixture state, including after MCP cancellation.
    daemon_threads = False

    def server_bind(self):
        TCPServer.server_bind(self)
        # The server is bound below to an IPv4 loopback address. No reverse DNS.
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]


class _UnixBridge(_Bridge):
    address_family = AF_UNIX

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_name = "127.0.0.1"


PRIVATE_BRIDGE_PORT = 19764


@contextmanager
def _observe_steps(steps: Mapping[str, Operation], *, route_suffixes=None, authorize=None, unix_socket=None):
    prefix = f"/v1/{token_hex(24)}"
    if route_suffixes is None:
        route_suffixes = {step_id: f"/steps/{step_id}" for step_id in steps}
    routes = {prefix + route_suffixes[step_id]: (step_id, operation) for step_id, operation in steps.items()}
    sequence = tuple(routes)
    lock = Lock()
    next_index = 0
    observed = []
    errors = {}

    def dispatch(path):
        nonlocal next_index
        if not lock.acquire(blocking=False):
            return 409, None
        try:
            if (authorize is not None and not authorize() or errors or
                    next_index == len(sequence) or path != sequence[next_index]):
                return 409, None
            step_id, operation = routes[path]
            # Claim before any app side effect. Failed steps are never replayed.
            next_index += 1
            try:
                result = operation()
                if not isinstance(result, AppResponse):
                    raise ValueError("Missing app operation observation")
                wire = result.encode()
            except Exception as exc:
                errors[step_id] = exc
                observed.append({"method": "POST", "path": path, "status": 502})
                return 502, None
            observed.append({"method": "POST", "path": path, "status": 200, "body": json.loads(wire)})
            return 200, wire
        finally:
            lock.release()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            self.send_error(405)

        def do_POST(self):
            if self.path not in routes:
                self.send_error(404)
                return
            if (self.headers.get_all("Host") != [host] or
                    any(self.headers.get_all(key) for key in ("Origin", "Sec-Fetch-Site"))):
                self.send_error(403)
                return
            if (self.headers.get_all("Content-Length", []) not in ([], ["0"]) or
                    any(self.headers.get_all(key) for key in ("Transfer-Encoding", "Expect"))):
                self.send_error(400)
                return
            # A client that has received the complete body can start the next
            # step even if this handler has not returned from its socket write.
            status, wire = dispatch(self.path)
            if wire is None:
                self.send_error(status)
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(wire)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(wire)

    if unix_socket is None:
        bridge = _Bridge(("127.0.0.1", 0), Handler)
        port = bridge.server_port
    else:
        bridge = _UnixBridge(os.fspath(unix_socket), Handler)
        unix_socket.chmod(0o600)
        port = PRIVATE_BRIDGE_PORT
    with bridge as server:
        host = f"127.0.0.1:{port}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://{host}{prefix}", observed, errors
        finally:
            server.shutdown()
            thread.join()


async def capture_steps(steps: Mapping[str, Operation], scratch: Path) -> list[dict]:
    """Run a fixed step sequence; return evidence only if every step was observed."""
    plan = dict(steps)
    if not 1 <= len(plan) <= MAX_STEPS or any(
            type(name) is not str or STEP_ID.fullmatch(name) is None or not callable(operation)
            for name, operation in plan.items()):
        raise ValueError("Expected 1–12 named, trusted fixture steps")
    return await _capture(plan, scratch, TOOL, _stage_benchmark_entrypoint)


def _typed_move_catalog(schema):
    arguments = kanboard_move_arguments()
    required = schema.get("required")
    return (schema.get("type") == "object" and schema.get("additionalProperties") is False
            and type(required) is list and len(required) == len(arguments)
            and all(key in required for key in arguments)
            and schema.get("properties") == {
                key: {"type": "integer", "const": value} for key, value in arguments.items()})


async def capture_kanboard_move(operation: Operation, scratch: Path) -> dict:
    """Invoke the typed tool once; no caller-supplied task, column, or route."""
    from .kanboard_tool_pin import stage_kanboard_entrypoint

    if not callable(operation):
        raise ValueError("Expected the approved Kanboard move callback")
    result, = await _capture({"move-task": operation}, scratch, KANBOARD_TOOL, stage_kanboard_entrypoint,
                             route_suffixes={"move-task": KANBOARD_MOVE_PATH},
                             typed_arguments=kanboard_move_arguments())
    return result


def _stage_benchmark_entrypoint(runtime: Path) -> Path:
    source = ARTIFACT.read_bytes()
    if sha256(source).hexdigest() != ARTIFACT_SHA256:
        raise ValueError("Unexpected generated Synapse artifact")
    entrypoint = runtime / ARTIFACT.name
    entrypoint.write_bytes(source)
    return entrypoint


async def _capture(plan, scratch, tool, stage_entrypoint, *, route_suffixes=None, typed_arguments=None):
    results, trace = [], []
    failure = None
    with TemporaryDirectory(prefix="patchtrial-step-mcp-", dir=scratch) as directory:
        runtime = Path(directory).resolve()
        server_file = stage_entrypoint(runtime)
        with (_observe_steps(plan, route_suffixes=route_suffixes) as (url, observed, failures),
              (runtime / "mcp.log").open("w") as log):
            prefix = urlsplit(url).path
            params = StdioServerParameters(command=sys.executable, args=[str(server_file)], cwd=runtime,
                env=python_child_environment(ENDPOINT_BASE_URL=url, HOME=str(runtime), TMPDIR=str(runtime),
                                             NO_PROXY="127.0.0.1", PATH=os.defpath))
            async with asyncio.timeout(30), stdio_client(params, errlog=log) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    catalog = (await session.list_tools()).tools
                    if ([entry.name for entry in catalog] != [tool] or
                            (typed_arguments is not None and not _typed_move_catalog(catalog[0].inputSchema))):
                        failure = ("catalog", ValueError("Unexpected Synapse tool catalog"))
                    else:
                        for step_id in plan:
                            path = prefix + (f"/steps/{step_id}" if route_suffixes is None else route_suffixes[step_id])
                            arguments = {"step_id": step_id} if typed_arguments is None else typed_arguments
                            try:
                                started = perf_counter_ns() if typed_arguments is not None else 0
                                status, app = await call_observed(session, tool, arguments,
                                    observed, trace, "POST", path)
                                if status != 200 or _wire(app) != _wire(observed[-1]["body"]):
                                    raise RuntimeError("Tool result did not match the loopback observation")
                                result = {"step": step_id, "tool": tool, "bridge_http": status, "app": app}
                                if typed_arguments is not None:
                                    result.update(arguments=dict(arguments), duration_ms=(perf_counter_ns() - started) // 1_000_000)
                                results.append(result)
                            except Exception as exc:
                                failure = (step_id, failures.get(step_id, exc))
                                break
            if failure is not None:
                step_id, reason = failure
                raise RuntimeError(f"Synapse capture stopped at {step_id}") from reason
            if len(results) != len(plan) or len(observed) != len(plan):
                raise RuntimeError("Incomplete fixture replay")
    return results
