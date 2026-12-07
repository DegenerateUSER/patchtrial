"""Host side of the reviewed macOS Python-call lane; no project imports here."""
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile

from .benchmark_verdict import loads_evidence_json
from .repo_repro import MAX_ARCHIVE, MAX_FILES, MAX_MEMBER, compact_value, relative, validate_plan, wire
from .synapse_capture import ARTIFACT, ARTIFACT_SHA256, AppResponse, capture_steps

SANDBOX = Path("/usr/bin/sandbox-exec")
WORKER = Path(__file__).resolve().with_name("repo_repro_worker.py")
WALL_SECONDS = 5
MAX_REPLY = 8192
DEPENDENCY_SUFFIXES = (".pth", ".pyc", ".so", ".pyd", ".dylib", ".dll", ".a", ".egg", ".zip")
REASONS = {
    "isolation": "The macOS Seatbelt isolation probe did not pass.",
    "process": "The isolated Python worker could not start or exited without a result.",
    "timeout": "The isolated Python operation exceeded its time limit.",
    "import": "The isolated Python module could not be imported. Check the staged sources and dependencies.",
    "call": "The isolated Python operation raised or was not a supported synchronous call.",
    "output": "The isolated Python operation did not return bounded JSON.",
}


@dataclass(frozen=True)
class _Python:
    executable: Path
    stdlib: Path
    libraries: tuple[Path, ...]

    @classmethod
    def current(cls):
        if (sys.platform != "darwin" or sys.implementation.name != "cpython"
                or not SANDBOX.is_file() or not sys.executable):
            raise RuntimeError("Repository replay requires macOS Seatbelt and a local CPython interpreter.")
        base = Path(sys.base_prefix).resolve(strict=True)
        # Framework installations use a launcher that spawns the actual Python.
        # Start that binary directly, without granting an extra exec or fork.
        framework = base / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
        executable = (framework if framework.is_file() else Path(sys.executable)).resolve(strict=True)
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        stdlib = (base / "lib" / f"python{version}").resolve(strict=True)
        if not executable.is_file() or not (stdlib / "lib-dynload").is_dir():
            raise RuntimeError("The isolated Python runtime has no supported standard library layout.")
        candidates = (base / "Python", base / "lib" / f"libpython{version}.dylib")
        libraries = tuple(dict.fromkeys(path.resolve(strict=True) for path in candidates if path.is_file()))
        return cls(executable, stdlib, libraries)


class _WorkerFailure(RuntimeError):
    pass


def _stage(files: dict[str, bytes], root: Path, *, dependencies: bool = False) -> None:
    if type(files) is not dict or len(files) > MAX_FILES:
        raise ValueError("Expected a bounded mapping of staged Python runtime files.")
    size = 0
    for name, content in files.items():
        relative(name)
        if (type(content) is not bytes or len(content) > MAX_MEMBER
                or (dependencies and name.casefold().endswith(DEPENDENCY_SUFFIXES))):
            raise ValueError("Unsupported file in the staged Python runtime.")
        size += len(content)
        if size > MAX_ARCHIVE:
            raise ValueError("The staged Python runtime exceeds its size limit.")
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)
        path.chmod(0o400)


def _layout(root: Path, worker: bytes) -> None:
    (root / "source").mkdir(mode=0o700)
    (root / "deps").mkdir(mode=0o700)
    (root / "worker.py").write_bytes(worker)
    # This harmless witness is deliberately not in any allowed read directory.
    (root / "host-witness").write_bytes(b"outside the app's read scope\n")


def _seatbelt(python: _Python, root: Path, work: Path) -> list[str]:
    source, deps, worker, request = root / "source", root / "deps", root / "worker.py", work / "request.json"
    dynload = python.stdlib / "lib-dynload"
    sites = tuple(python.stdlib / name for name in ("site-packages", "dist-packages"))
    # Hand path values to Seatbelt separately rather than interpolating them into Scheme.
    parameters = {}

    def rule(kind, path):
        name = f"P{len(parameters)}"
        parameters[name] = str(path)
        return f'({kind} (param "{name}"))'

    executable = rule("literal", python.executable)
    system = '(subpath "/usr/lib") (subpath "/System/Library")'
    libraries = " ".join(rule("literal", path) for path in python.libraries)
    readable = " ".join(rule("subpath", path) for path in (python.stdlib, source, deps))
    private = " ".join(rule("literal", path) for path in (worker, request, work))
    excluded = " ".join(rule("subpath", path) for path in sites)
    # CPython/realpath need metadata on these ancestors, not their contents.
    ancestors = set().union(*(set(path.parents) for path in
                             (python.executable, python.stdlib, *python.libraries, source, deps, worker, request)))
    metadata = " ".join(rule("literal", path) for path in sorted(ancestors))
    profile = f'''(version 1)
(deny default)
(deny network*)
(deny process-fork)
(allow process-exec {executable})
(allow file-read* file-map-executable {executable} {libraries} {system})
(allow file-read-data (literal "/"))
(allow file-read-metadata {metadata})
(allow file-read* {readable} {private})
(allow file-map-executable {rule("subpath", dynload)})
(deny file-read* file-map-executable {excluded})
(allow sysctl-read)
'''
    definitions = [argument for name, value in parameters.items() for argument in ("-D", f"{name}={value}")]
    return [str(SANDBOX), *definitions, "-p", profile]


def _invoke(python: _Python, root: Path, work: Path, *, import_root: str | None = None) -> dict:
    mode = "probe" if import_root is None else "call"
    env = {"HOME": str(work), "TMPDIR": str(work), "PATH": "", "LC_ALL": "C", "TZ": "UTC"}
    command = [*_seatbelt(python, root, work), str(python.executable), "-I", "-S", "-B", "-X", "utf8",
               str(root / "worker.py"), mode, str(python.executable), str(python.stdlib), str(root),
               str(work), import_root or "."]
    try:
        # A regular anonymous file is bounded by the worker's hard RLIMIT_FSIZE;
        # not a pipe accumulated without a size limit in the server process.
        with TemporaryFile(dir=work) as output:
            result = subprocess.run(command, cwd=work, env=env, close_fds=True, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.DEVNULL, timeout=WALL_SECONDS, check=False)
            if result.returncode:
                raise _WorkerFailure("isolation" if result.returncode == 70 else "process")
            output.seek(0)
            raw = output.read(MAX_REPLY + 1)
    except subprocess.TimeoutExpired:
        raise _WorkerFailure("timeout") from None
    except OSError:
        raise _WorkerFailure("process") from None
    try:
        if len(raw) > MAX_REPLY or type(reply := loads_evidence_json(raw)) is not dict:
            raise ValueError
        return reply
    except (ValueError, RecursionError):
        raise _WorkerFailure("output") from None


def driver_identity() -> dict:
    """Bind the runner, interpreter, worker and pinned Synapse artifact after a real probe."""
    python = _Python.current()
    worker = WORKER.read_bytes()
    if sha256(ARTIFACT.read_bytes()).hexdigest() != ARTIFACT_SHA256:
        raise RuntimeError("The generated Synapse artifact does not match its pin.")
    with TemporaryDirectory(prefix="repo-python-probe-") as directory:
        root = Path(directory).resolve()
        _layout(root, worker)
        work = root / "probe"
        work.mkdir(mode=0o700)
        try:
            verified = _invoke(python, root, work)
        except _WorkerFailure as exc:
            raise RuntimeError(REASONS[exc.args[0]]) from None
        if verified != {"probe": "seatbelt"}:
            raise RuntimeError(REASONS["isolation"])
    with python.executable.open("rb") as executable:
        interpreter_sha = file_digest(executable, "sha256").hexdigest()
    return {"sandbox": "macos-seatbelt", "python": ".".join(map(str, sys.version_info[:3])),
            "interpreter_sha256": interpreter_sha, "runner_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "worker_sha256": sha256(worker).hexdigest(), "synapse_sha256": ARTIFACT_SHA256}


def _observe(python, root, import_root, operation, row):
    tag = row["id"]
    path = f"/python-checks/{tag}"
    try:
        with TemporaryDirectory(prefix="assertion-", dir=root) as directory:
            work = Path(directory)
            # The worker receives no step label, expected answer, reported answer, or rationale.
            (work / "request.json").write_bytes(wire({"operation": operation, "input": row["input"]}))
            reply = _invoke(python, root, work, import_root=import_root)
        if reply.keys() == {"value"}:
            return AppResponse("GET", path, 200, {"status": "RETURNED", "value": compact_value(reply["value"])})
        error = reply.get("error")
        if reply.keys() == {"error"} and error in ("import", "call", "output"):
            raise _WorkerFailure(error)
        raise _WorkerFailure("output")
    except _WorkerFailure as exc:
        reason = REASONS[exc.args[0]]
    except OSError:
        reason = REASONS["process"]
    except (ValueError, RecursionError):
        reason = REASONS["output"]
    return AppResponse("GET", path, 500, {"status": "INFRASTRUCTURE_ERROR", "reason": reason})


async def replay(files: dict[str, bytes], deps: dict[str, bytes], import_root: str,
                 plan: dict, work_parent: Path) -> list[dict]:
    """Run one isolated worker per approved assertion via the pinned Synapse tool."""
    python = _Python.current()
    if import_root != ".":
        relative(import_root)
    frozen = validate_plan(plan, files, import_root)
    with TemporaryDirectory(prefix="repo-python-", dir=work_parent) as directory:
        root = Path(directory).resolve()
        _layout(root, WORKER.read_bytes())
        _stage(files, root / "source")
        _stage(deps, root / "deps", dependencies=True)
        steps = {row["id"]: (lambda row=row: _observe(python, root, import_root, frozen["operation"], row))
                 for row in frozen["checks"]}
        try:
            return await capture_steps(steps, root)
        except Exception as exc:
            # MCP transport/AnyIO can raise an ExceptionGroup, not a runner error.
            raise RuntimeError("The pinned Synapse tool did not complete a valid capture.") from exc
