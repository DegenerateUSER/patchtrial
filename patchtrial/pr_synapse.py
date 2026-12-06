"""Sealed Synapse tool catalogs for reviewed, fixed-scope PR replays."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .engine import call_observed
from .kanboard_tool_pin import CONTRACT as KANBOARD_CONTRACT, CONTRACT_SHA256, SERVER_SHA256
from .operators import parse_json_map
from .synapse_capture import KANBOARD_MOVE_PATH, KANBOARD_TOOL, _observe_steps, kanboard_move_arguments
from .team_config import KANBOARD_CASE_ID


SYNAPSE_VERSION = "0.1.9"
HELDOUT_CASE = "datasette-512"
TOOLS = {"datasette-1980": "capture_sort_menu", KANBOARD_CASE_ID: KANBOARD_TOOL,
         HELDOUT_CASE: "capture_about_footer"}
HEX256 = re.compile(r"[0-9a-f]{64}\Z")
MAX_CATALOG_BYTES = 16_384
IDENTITY_FIELDS = ("case_id", "contract_sha256", "generated_sha256")
CLI_SHA256 = "014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba"
SANDBOX = Path("/usr/bin/sandbox-exec")
CONTRACTS = Path(__file__).resolve().with_name("pr_contracts")


@dataclass(frozen=True)
class Surface:
    source: Path
    contract_sha256: str
    generated_sha256: str
    server_name: str
    selector: str
    path: str
    arguments: tuple[tuple[str, str | int], ...]


SURFACES = {"datasette-1980": Surface(
    CONTRACTS / "datasette_1980.py", "b1544e5e3964740b9a32e5c79d4121332f7ea9691372af725ab4aadb6659f200",
    "ca1f1d864001a22d8dfb959f85848e7ced93c971edf2608df4cd25c688513e72", "patchtrial-datasette-1980",
    "POST /replay/{probe}", "/replay/sort-menu", (("probe", "sort-menu"),),
), KANBOARD_CASE_ID: Surface(
    KANBOARD_CONTRACT, CONTRACT_SHA256, SERVER_SHA256, "patchtrial-kanboard-move",
    "POST /kanboard/tasks/{task_id}/move/{column_id}/capture-estimate", KANBOARD_MOVE_PATH,
    tuple(kanboard_move_arguments().items()),
)}

REVISION_B = {
    "datasette-1980": replace(SURFACES["datasette-1980"], source=CONTRACTS / "datasette_1980_b.py",
        contract_sha256="adda343cc1afa4ffdea121878e55f2b997a4865897ddaf64565d10d7448ad26d",
        generated_sha256="0d4fff629449cef8abccdff2fc2812b6c91fa060bd00214c6b7d7ecb3d94e7b1"),
    KANBOARD_CASE_ID: replace(SURFACES[KANBOARD_CASE_ID], source=CONTRACTS / "kanboard_5376_b.py",
        contract_sha256="68049236864683771476f3d5630d675873819d765693c5bcc4d73970c467eaee",
        generated_sha256="b90c38d1b52dc65dfd0d51432b23bcf9b1b5c36cb4382f07b61a56e3f7d08dcf"),
}

# The macOS-only held-out selector never changes the Linux worker's allowlist.
HELDOUT_A = Surface(CONTRACTS / "datasette_512.py",
    "8931ba7d338f8d60ce1df6e2b841a673e7e19b6eb71c2579c7f6cf632c230b82",
    "4289769822101288071c9967ae49b4cb4b45d2980e6693ffafd0c982d384bd1e",
    "patchtrial-datasette-512", "POST /replay/{probe}", "/replay/about-footer", (("probe", "about-footer"),))
HELDOUT_B = replace(HELDOUT_A, source=CONTRACTS / "datasette_512_b.py",
    contract_sha256="101102a5deeabc317c3efd70b828819d2107a81e646bb028554e5c852ed38152",
    generated_sha256="90a3e54e6ef2f0a8416503b5810b49240018ff84e3331bc77f579c0a78f5f925")


class CatalogError(ValueError):
    """Do not dispatch a PR replay without matching approved discovery."""


class DiscoveryUnavailable(CatalogError):
    """The pinned generator or its authentic tools/list could not be read."""


class CatalogChanged(CatalogError):
    def __init__(self, live):
        super().__init__("Live Synapse catalog no longer matches approval")
        self.live = live


class InvocationError(RuntimeError):
    """The approved generated tool may have reached the isolated worker."""


def selected_surface(case_id, selector=None):
    """Read one owner-only atomic revision selection; only built-in pins are selectable."""
    try:
        is_heldout = case_id == HELDOUT_CASE
        surface = HELDOUT_A if is_heldout else SURFACES[case_id]
        if selector is None:
            return surface
        parent = selector.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError("Selector parent must be owner-only")
        with os.fdopen(os.open(selector, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o600 or
                    meta.st_uid != os.getuid() or meta.st_nlink != 1 or not 0 < meta.st_size <= 256):
                raise ValueError("Selector must be a bounded owner-only regular file")
            raw = stream.read(257)
        if len(raw) != meta.st_size:
            raise ValueError("Selector changed during read")
        plan = json.loads(raw, object_pairs_hook=parse_json_map)
        keys = {HELDOUT_CASE} if is_heldout else set(SURFACES)
        if type(plan) is not dict or plan.keys() != keys or any(value not in ("A", "B") for value in plan.values()):
            raise ValueError("Choose one reviewed revision per case")
        if plan[case_id] == "B":
            return HELDOUT_B if is_heldout else REVISION_B[case_id]
        return surface
    except (KeyError, OSError, TypeError, UnicodeError, ValueError) as exc:
        raise DiscoveryUnavailable("Reviewed Synapse surface or catalog selector unavailable") from exc


def _wire(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def seal_catalog(raw, *, case_id, contract_sha256, generated_sha256):
    """Bind the complete unpaginated tools/list result to the reviewed surface and bytes."""
    if (type(case_id) is not str or case_id not in TOOLS or
            any(type(value) is not str or not HEX256.fullmatch(value)
                for value in (contract_sha256, generated_sha256))):
        raise CatalogError("Unknown reviewed Synapse surface")
    if type(raw) is not dict or raw.keys() != {"tools"}:
        raise CatalogError("Expected one complete Synapse catalog page")
    tools = raw["tools"]
    if type(tools) is not list or len(tools) != 1:
        raise CatalogError("Expected exactly one allowlisted Synapse tool")
    tool = tools[0]
    if (type(tool) is not dict or tool.get("name") != TOOLS[case_id] or
            type(tool.get("inputSchema")) is not dict or tool["inputSchema"].get("type") != "object"):
        raise CatalogError("Unexpected Synapse tool name or schema")
    try:
        raw_bytes = _wire(raw)
        if len(raw_bytes) > MAX_CATALOG_BYTES:
            raise CatalogError("Synapse catalog exceeded its size limit")
        payload = {"case_id": case_id, "synapse_cli_version": SYNAPSE_VERSION,
                   "contract_sha256": contract_sha256, "generated_sha256": generated_sha256,
                   "catalog": json.loads(raw_bytes)}
        return {**payload, "catalog_sha256": sha256(_wire(payload)).hexdigest()}
    except (TypeError, ValueError, RecursionError) as exc:
        raise CatalogError("Invalid Synapse catalog content") from exc


def require_catalog(approved, live):
    """Reject missing, tampered or stale approval before a tool can be called."""
    try:
        for sealed in (approved, live):
            content = seal_catalog(sealed["catalog"], **{key: sealed[key] for key in IDENTITY_FIELDS})
            if type(sealed) is not dict or _wire(sealed) != _wire(content):
                raise CatalogError("Invalid Synapse catalog seal")
        if _wire(approved) != _wire(live):
            raise CatalogChanged(live)
    except (KeyError, TypeError, RecursionError) as exc:
        raise CatalogError("Missing approved or live Synapse catalog") from exc


def _sandbox(runtime, port=None):
    rule = (f'(version 1) (allow default) (deny network*) (deny file-write*) '
            f'(allow file-write* (subpath {json.dumps(str(runtime))}))')
    if port is not None:
        rule += f' (allow network-outbound (remote ip "localhost:{port}"))'
    return [str(SANDBOX), "-p", rule]


def _environment(runtime):
    return {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "HOME": str(runtime), "TMPDIR": str(runtime),
            "LC_ALL": "C", "SYNAPSE_TELEMETRY": "0", "CI": "1", "NO_COLOR": "1"}


LINUX_PYTHON = "/opt/patchtrial/app/bin/python"
LINUX_PROTOCOL = "/support/pr_linux_process.py"
LINUX_VENDOR_BUNDLE_SHA = "02673ade6e53995be2e5259e68aca06ee5aa367e51135da9116288a73645c6ab"
LINUX_VENDOR_MOUNT = "/opt/patchtrial/pr-vendor"
LINUX_ENV = {"SYNAPSE_TELEMETRY": "0", "CI": "1", "NO_COLOR": "1"}


class ReviewedSynapse:
    """Fresh vendor Auto discovery in a private staging dir; no unkeyed cache or alternate transport."""

    def __init__(self, executable: Path | None, scratch: Path, *, worker=None, vendor: Path | None = None,
                 selector: Path | None = None, heldout_selector: Path | None = None):
        self.executable = executable
        self.scratch = scratch
        self.worker = worker
        self.vendor = vendor
        self.selector = selector
        self.heldout_selector = heldout_selector

    def readiness_reason(self, case_id):
        if case_id not in SURFACES and (case_id != HELDOUT_CASE or self.worker is not None):
            return "NO_APPROVED_SYNAPSE_SURFACE"
        if self.worker is not None:
            if self.vendor is None or not self.vendor.is_dir():
                return "PINNED_SYNAPSE_VENDOR_UNAVAILABLE"
            return self.worker.readiness_reason()
        if platform.system() != "Darwin" or platform.machine() != "arm64" or not SANDBOX.is_file():
            return "SYNAPSE_RUNTIME_UNSUPPORTED"
        if self.executable is None or not self.executable.is_file():
            return "PINNED_SYNAPSE_CLI_UNAVAILABLE"
        return None

    def _surface(self, case_id):
        return selected_surface(case_id, self.heldout_selector if case_id == HELDOUT_CASE else self.selector)

    def _build(self, case_id, surface, runtime):
        try:
            contract = surface.source.read_bytes()
            if sha256(contract).hexdigest() != surface.contract_sha256:
                raise DiscoveryUnavailable("The reviewed route contract did not match its pin")
            (runtime / "app.py").write_bytes(contract)
            with (runtime / "build.log").open("wb") as log:
                if self.worker is None:
                    self._mac_build(surface, runtime, log)
                else:
                    with self._linux_command(runtime, ["generate", case_id], timeout=30, writable=True) as argv:
                        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       check=True, timeout=34)
            entrypoint = runtime / "synapse_auto_server.py"
            if (entrypoint.is_symlink() or not entrypoint.is_file() or entrypoint.stat().st_size > 32_768 or
                    sha256(entrypoint.read_bytes()).hexdigest() != surface.generated_sha256):
                raise DiscoveryUnavailable("Generated Synapse server did not match its reviewed pin")
            return entrypoint
        except (OSError, subprocess.SubprocessError) as exc:
            raise DiscoveryUnavailable("Official Synapse discovery failed") from exc

    def _mac_build(self, surface, runtime, log):
        if self.executable is None:
            raise DiscoveryUnavailable("PINNED_SYNAPSE_CLI_UNAVAILABLE")
        cli = self.executable.resolve(strict=True)
        if sha256(cli.read_bytes()).hexdigest() != CLI_SHA256:
            raise DiscoveryUnavailable("The Synapse CLI executable did not match its pin")
        argv = [*_sandbox(runtime), "/opt/homebrew/bin/node", str(cli)]
        env = _environment(runtime)
        version = subprocess.run([*argv, "--version"], cwd=runtime, env=env,
                                 capture_output=True, check=True, timeout=5)
        if version.stdout.strip() != SYNAPSE_VERSION.encode():
            raise DiscoveryUnavailable("Unexpected Synapse CLI version")
        subprocess.run([*argv, "build", "--auto", "--local", "--provider", "ollama",
                        "--llm-base-url", "http://127.0.0.1:1", "--server-name", surface.server_name,
                        "--discover", "--endpoints", surface.selector],
                       cwd=runtime, env=env, stdin=subprocess.DEVNULL, stdout=log,
                       stderr=subprocess.STDOUT, check=True, timeout=12)

    def _linux_command(self, runtime, args, *, timeout, writable=False, bridge=None, interactive=False):
        from .pr_linux_worker import Mount

        if self.worker is None:
            raise DiscoveryUnavailable("Linux Synapse worker is not configured")
        mounts = [Mount(runtime, "/work", writable),
                  Mount(Path(__file__).resolve().with_name("pr_linux_process.py"), LINUX_PROTOCOL)]
        if writable:
            from .pr_vendor_pin import verify_vendor

            if self.vendor is None:
                raise DiscoveryUnavailable("Pinned Synapse vendor directory is missing")
            verify_vendor(self.vendor)
            mounts.append(Mount(self.vendor, LINUX_VENDOR_MOUNT))
        if bridge is not None:
            mounts.append(Mount(bridge, "/bridge/socket"))
        return self.worker.command([LINUX_PYTHON, "-I", "-B", LINUX_PROTOCOL, *args],
            mounts=tuple(mounts), environment=LINUX_ENV, timeout=timeout, interactive=interactive)

    @asynccontextmanager
    async def _session(self, case_id, runtime, entrypoint, url=None, bridge=None):
        if self.worker is None:
            env = _environment(runtime)
            port = None
            if url is not None:
                port = urlsplit(url).port
                env.update(ENDPOINT_BASE_URL=url, NO_PROXY="127.0.0.1")
            command = nullcontext([*_sandbox(runtime, port), sys.executable, "-I", "-B", str(entrypoint)])
            limit = 34
        else:
            env = None
            limit = 64 if url else 18
            command = self._linux_command(runtime, ["serve", case_id] + ([url] if url else []),
                timeout=limit, bridge=bridge, interactive=True)
        with command as argv, (runtime / "mcp.log").open("w") as log:
            params = StdioServerParameters(command=argv[0], args=argv[1:], cwd=runtime, env=env)
            async with asyncio.timeout(limit), stdio_client(params, errlog=log) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    yield session

    async def _list(self, session, case_id, surface):
        try:
            result = await session.list_tools()
            return seal_catalog(result.model_dump(mode="json", by_alias=True, exclude_none=True),
                                case_id=case_id, contract_sha256=surface.contract_sha256,
                                generated_sha256=surface.generated_sha256)
        except Exception as exc:
            raise DiscoveryUnavailable("Could not read an allowlisted live tools/list") from exc

    async def review(self, case_id):
        if reason := self.readiness_reason(case_id):
            raise DiscoveryUnavailable(reason)
        surface = self._surface(case_id)
        try:
            with TemporaryDirectory(prefix="pr-discovery-", dir=self.scratch) as name:
                runtime = Path(name).resolve()
                entrypoint = await asyncio.to_thread(self._build, case_id, surface, runtime)
                async with self._session(case_id, runtime, entrypoint) as session:
                    return await self._list(session, case_id, surface)
        except CatalogError:
            raise
        except Exception as exc:
            raise DiscoveryUnavailable("Live Synapse discovery unavailable") from exc

    async def invoke(self, case_id, approved, operation):
        """Call the one named tool with fixed typed arguments on the same MCP session as tools/list."""
        surface = self._surface(case_id)
        require_catalog(approved, approved)
        if reason := self.readiness_reason(case_id):
            raise DiscoveryUnavailable(reason)
        failure = None
        response = None
        may_dispatch = False
        try:
            with TemporaryDirectory(prefix="pr-invoke-", dir=self.scratch) as name:
                runtime = Path(name).resolve()
                entrypoint = await asyncio.to_thread(self._build, case_id, surface, runtime)
                armed = Event()
                socket_dir = (TemporaryDirectory(prefix="pr-sock-", dir=self.scratch)
                              if self.worker is not None else nullcontext(None))
                with socket_dir as socket_root, _observe_steps(
                    {"replay": operation}, route_suffixes={"replay": surface.path}, authorize=armed.is_set,
                    unix_socket=Path(socket_root) / "bridge.sock" if socket_root else None,
                ) as (url, observed, _):
                    bridge = Path(socket_root) / "bridge.sock" if socket_root else None
                    async with self._session(case_id, runtime, entrypoint, url, bridge) as session:
                        try:
                            live = await self._list(session, case_id, surface)
                            require_catalog(approved, live)
                        except CatalogError as exc:
                            failure = exc
                        else:
                            # The vendor's Any does not widen the caller-facing input.
                            # Only host constants may populate the tool arguments.
                            args = dict(surface.arguments)
                            if case_id == KANBOARD_CASE_ID and (
                                args != kanboard_move_arguments() or any(type(value) is not int for value in args.values())
                            ):
                                raise CatalogError("Kanboard replay requires fixed reviewed integers")
                            trace = []
                            start = perf_counter_ns()
                            may_dispatch = True
                            armed.set()
                            try:
                                status, app = await call_observed(session, TOOLS[case_id], args,
                                    observed, trace, "POST", urlsplit(url).path + surface.path)
                            finally:
                                armed.clear()
                            if status != 200 or len(observed) != 1 or _wire(app) != _wire(observed[0]["body"]):
                                raise RuntimeError("Generated MCP tool result did not match the bridge observation")
                            response = {"tool": TOOLS[case_id], "arguments": args, "bridge_http": status,
                                        "app": app, "catalog_sha256": live["catalog_sha256"],
                                        "duration_ms": (perf_counter_ns() - start) // 1_000_000}
        except DiscoveryUnavailable:
            raise
        except Exception as exc:
            if failure is not None:
                raise failure from exc
            if may_dispatch:
                raise InvocationError("Generated Synapse invocation or worker failed") from exc
            raise DiscoveryUnavailable("Generated Synapse session did not complete") from exc
        if failure is not None:
            raise failure
        return response
