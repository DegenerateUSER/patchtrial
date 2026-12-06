"""Local rootless Podman transport for the two reviewed PR replays.

The caller owns catalog approval, reviewed bytes, and the pinned image. This
module checks the local transport; it is not a sandbox for arbitrary jobs.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
from pwd import getpwuid
import re
import selectors
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Iterator
from uuid import uuid4


PODMAN = "/usr/bin/podman"
ENV = "/usr/bin/env"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
HOST_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
PROBE_SECONDS = 8
PROBE_BYTES = 64 * 1024
CLEANUP_SECONDS = 8
MAX_TIMEOUT = 64
GUEST_PYTHON = "/opt/patchtrial/app/bin/python"
GUEST_BINARIES = frozenset({GUEST_PYTHON, "/opt/patchtrial/kanboard/php", "/usr/bin/sqlite3"})
MOUNT_ROOTS = frozenset({"work", "vendor", "support", "source", "fixture", "data"})
VENDOR_TARGET = "/opt/patchtrial/pr-vendor"
BRIDGE_TARGET = "/bridge/socket"
REVIEWED_CASES = frozenset({"datasette-1980", "kanboard-5376"})
VENDOR_BIN = "synapse/node_modules/.bin"
VENDOR_LINKS = {
    "node-gyp-build": "../node-gyp-build/bin.js",
    "node-gyp-build-optional": "../node-gyp-build/optional.js",
    "node-gyp-build-test": "../node-gyp-build/build-test.js",
    "proto-loader-gen-types": "../@grpc/proto-loader/build/bin/proto-loader-gen-types.js",
    "synapse": "../@2ndbrainlabs-ai/synapse-cli/dist/index.js",
}
PATH_PART = re.compile(r"[A-Za-z0-9_.-]+")
PRIVATE_NAMES = frozenset({
    ".aws", ".config", ".docker", ".env", ".git", ".gnupg", ".kube", ".npmrc", ".ssh", ".netrc", ".var",
    "app-config", "journal", "shared-journal", "private-state", "team-config.json", "operators.json", "server.lock",
    "docker.sock", "podman.sock", "containerd.sock", "cri-o.sock",
    "runs.sqlite3", "runs.sqlite3-shm", "runs.sqlite3-wal", "runs.sqlite3-journal",
})
SYSTEM_ROOTS = frozenset({"bin", "boot", "dev", "etc", "lib", "lib64", "proc", "root", "sbin", "sys", "usr"})
GUEST_ENV = {"HOME": "/tmp", "TMPDIR": "/tmp", "PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}
ALLOWED_ENV = {"SYNAPSE_TELEMETRY": "0", "CI": "1", "NO_COLOR": "1", "DATA_DIR": "/data",
               "LOG_DRIVER": "file", "TZ": "UTC"}
RUN_FLAGS = (
    "--rm", "--pull=never", "--platform=linux/arm64", "--network=none", "--no-hosts",
    "--hostname=patchtrial", "--read-only", "--read-only-tmpfs=false", "--image-volume=ignore",
    "--http-proxy=false", "--unsetenv-all", "--userns=keep-id:uid=10000,gid=10000", "--user=10000:10000",
    "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pid=private", "--ipc=private", "--uts=private",
    "--cgroupns=private", "--cgroups=enabled", "--memory=512m", "--memory-swap=512m", "--pids-limit=64", "--cpus=1",
    "--stop-timeout=2", "--log-driver=none", "--no-healthcheck", "--umask=0077",
    "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=32m,mode=1777",
)


class WorkerError(RuntimeError):
    """Fixed worker reason code; never a child diagnostic."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class Mount:
    """One trusted, caller-approved source, read-only unless explicitly staged writable."""

    source: Path
    target: str
    writable: bool = False


def _guest_path(value: object) -> tuple[str, ...]:
    if type(value) is not str or len(value) > 1024 or not value.startswith("/"):
        raise ValueError("Invalid worker path")
    parts = tuple(value[1:].split("/"))
    if any(part in {".", ".."} or not PATH_PART.fullmatch(part) for part in parts):
        raise ValueError("Invalid worker path")
    return parts


def _check_tree(root: Path, uid: int, *, vendor: bool) -> None:
    # A read-only directory can still expose a host socket. Inspect every
    # entry, never follow links, and bound the walk. Bind mounts are also
    # nonrecursive so nested mount points cannot expose another filesystem.
    todo = [root]
    count = 0
    while todo:
        with os.scandir(todo.pop()) as directory:
            for entry in directory:
                count += 1
                info = entry.stat(follow_symlinks=False)
                if count > 40_000 or entry.name.lower() in PRIVATE_NAMES or info.st_uid not in {uid, 0}:
                    raise ValueError("Unsafe worker directory contents")
                if (vendor and stat.S_ISLNK(info.st_mode) and entry.name in VENDOR_LINKS
                        and Path(entry.path).parent == root / VENDOR_BIN
                        and os.readlink(entry.path) == VENDOR_LINKS[entry.name]):
                    continue  # All components of the reviewed relative destination are walked separately.
                if info.st_mode & 0o022:
                    raise ValueError("Unsafe worker directory contents")
                if stat.S_ISDIR(info.st_mode):
                    todo.append(Path(entry.path))
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Unsafe worker directory contents")


def _host_source(path: Path, *, bridge: bool, writable: bool, vendor: bool) -> bool:
    """Check a stable staged path; return whether it is a directory."""
    if not isinstance(path, Path):
        raise ValueError("Invalid worker mount source")
    value = str(path)
    parts = path.parts
    uid = os.getuid()
    if (path.anchor != "/" or not 3 <= len(parts) or len(value) > 4096
            or any(not ch.isprintable() or ch in ",:=\"'\\" for ch in value)
            or any(part == ".." or part.lower() in PRIVATE_NAMES for part in parts[1:])
            or parts[1] in SYSTEM_ROOTS or (parts[1] in {"home", "Users"} and len(parts) < 4)
            or (parts[1] == "run" and (len(parts) < 5 or parts[2:4] != ("user", str(uid))))):
        raise ValueError("Invalid worker mount source")
    try:
        if path == Path(getpwuid(uid).pw_dir):
            raise ValueError("Cannot mount a home directory")
        for parent in reversed(path.parents):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {uid, 0}
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
                raise ValueError("Unsafe worker mount ancestry")
        info = path.lstat()
        mode = info.st_mode
        if bridge:
            parent = path.parent.lstat()
            if (not stat.S_ISSOCK(mode) or info.st_uid != uid or parent.st_uid != uid or parent.st_mode & 0o077):
                raise ValueError("Expected a private worker bridge socket")
            return False
        if info.st_uid not in ({uid} if writable else {uid, 0}) or mode & (0o077 if writable else 0o022):
            raise ValueError("Unsafe worker mount permissions")
        if stat.S_ISDIR(mode):
            _check_tree(path, uid, vendor=vendor)
            return True
        if not stat.S_ISREG(mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular worker mount source")
        return False
    except (OSError, KeyError, UnicodeError):
        raise ValueError("Worker mount source is unavailable") from None


def _protocol(argv: list[str], mode: str) -> bool:
    # The reviewed caller supplies and pins the actual protocol script bytes.
    return (len(argv) in ((6, 7) if mode == "serve" else (6,))
            and argv[:5] == [GUEST_PYTHON, "-I", "-B", "/support/pr_linux_process.py", mode]
            and argv[5] in REVIEWED_CASES)


def _mount_flags(mounts: tuple[Mount, ...], argv: list[str], interactive: bool) -> list[str]:
    if type(mounts) is not tuple or len(mounts) > 16:
        raise ValueError("Invalid worker mounts")
    flags = []
    targets: set[str] = set()
    for mount in mounts:
        if type(mount) is not Mount or type(mount.writable) is not bool:
            raise ValueError("Invalid worker mount")
        target = mount.target
        parts = _guest_path(target)
        bridge = target == BRIDGE_TARGET
        vendor = target == VENDOR_TARGET
        if bridge:
            if not interactive or mount.writable or not _protocol(argv, "serve"):
                raise ValueError("Worker bridge is only for interactive MCP")
        elif vendor:
            if interactive or mount.writable or not _protocol(argv, "generate"):
                raise ValueError("Worker vendor mount is only for generation")
        elif parts[0] not in MOUNT_ROOTS or (mount.writable and parts[0] not in {"work", "data"}):
            raise ValueError("Invalid worker mount target")
        if any(other == target or other.startswith(target + "/") or target.startswith(other + "/")
               for other in targets):
            raise ValueError("Overlapping worker mount targets")
        targets.add(target)
        is_dir = _host_source(mount.source, bridge=bridge, writable=mount.writable, vendor=vendor)
        if vendor and not is_dir:
            raise ValueError("Expected a vendor directory")
        mode = "rw" if mount.writable else "ro"
        execution = "exec" if vendor else "noexec"
        flags.append(f"--mount=type=bind,src={mount.source},dst={target},{mode},nosuid,nodev,{execution},"
                     "bind-nonrecursive,bind-propagation=private")
    return flags


def _run_flags(argv, mounts, cwd, environment, timeout, interactive) -> tuple[list[str], list[str]]:
    if (type(argv) not in (tuple, list) or not 1 <= len(argv) <= 64
            or any(type(arg) is not str or len(arg) > 4096 or "\x00" in arg for arg in argv)
            or argv[0] not in GUEST_BINARIES):
        raise ValueError("Unsupported worker argv")
    guest = list(argv)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT or type(interactive) is not bool:
        raise ValueError("Invalid worker run bounds")
    if _guest_path(cwd)[0] not in MOUNT_ROOTS:
        raise ValueError("Invalid worker workdir")
    if environment is None:
        environment = {}
    if (type(environment) is not dict or len(environment) > len(ALLOWED_ENV)
            or any(type(key) is not str or type(value) is not str
                   or value != ALLOWED_ENV.get(key) for key, value in environment.items())):
        raise ValueError("Unsupported worker environment")
    flags = _mount_flags(mounts, guest, interactive)
    flags.extend(f"--env={key}={value}" for key, value in (GUEST_ENV | environment).items())
    flags.extend((f"--timeout={timeout}", f"--workdir={cwd}", f"--entrypoint={guest[0]}"))
    if interactive:
        flags.append("--interactive")
    return flags, guest[1:]


def _host_environment(uid: int) -> dict[str, str]:
    runtime = Path(f"/run/user/{uid}")
    try:
        home = getpwuid(uid).pw_dir
        info = runtime.lstat()
        if (not Path(home).is_absolute() or Path(home) == Path("/")
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700):
            raise WorkerError("ROOTLESS_RUNTIME_UNAVAILABLE")
    except (KeyError, OSError, ValueError):
        raise WorkerError("ROOTLESS_RUNTIME_UNAVAILABLE") from None
    return {"HOME": home, "XDG_RUNTIME_DIR": str(runtime), "PATH": HOST_PATH, "LC_ALL": "C"}


@contextmanager
def _launcher(environment: dict[str, str]):
    # Keep the dedicated account's local Podman store and runtime. Override
    # mounts/hooks/config and scrub the launching environment even when MCP
    # starts this argv with its own host environment.
    with TemporaryDirectory(prefix="patchtrial-pr-podman-", dir=environment["XDG_RUNTIME_DIR"]) as dirname:
        root = Path(dirname)
        conf, mounts, hooks = (root / name for name in ("containers.conf", "mounts.conf", "hooks"))
        conf.touch(mode=0o600, exist_ok=False)
        mounts.touch(mode=0o600, exist_ok=False)
        hooks.mkdir(mode=0o700)
        env = {**environment, "CONTAINERS_CONF": str(conf), "TMPDIR": dirname}
        prefix = (ENV, "-i", *(f"{key}={value}" for key, value in env.items()), PODMAN,
                  "--remote=false", "--events-backend=none", f"--hooks-dir={hooks}", f"--default-mounts-file={mounts}")
        yield prefix, root


def _podman(prefix: tuple[str, ...], *args: str, deadline: float) -> tuple[int, bytes]:
    """Bound control output and wall time; never retain diagnostics or run a guest."""
    with subprocess.Popen((*prefix, *args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={}, cwd="/", close_fds=True, start_new_session=True) as child:
        try:
            assert child.stdout is not None
            result = bytearray()
            with selectors.DefaultSelector() as io:
                io.register(child.stdout, selectors.EVENT_READ)
                while (remaining := deadline - monotonic()) > 0 and io.select(remaining):
                    chunk = os.read(child.stdout.fileno(), min(8192, PROBE_BYTES + 1 - len(result)))
                    if not chunk:
                        return child.wait(timeout=max(0, deadline - monotonic())), bytes(result)
                    result.extend(chunk)
                    if len(result) > PROBE_BYTES:
                        break
            raise ValueError("Podman control limit exceeded")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=1)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _bad_constant(_):
    raise ValueError("Invalid JSON constant")


def _probe_json(prefix: tuple[str, ...], *args: str, reason: str, deadline: float):
    try:
        rc, raw = _podman(prefix, *args, deadline=deadline)
        if rc:
            raise ValueError("Probe failed")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_bad_constant)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise WorkerError(reason) from None


def _record(value: object) -> dict:
    return value if type(value) is dict else {}


def _exists(prefix: tuple[str, ...], identifier: str, deadline: float) -> bool:
    rc, _ = _podman(prefix, "container", "exists", identifier, deadline=deadline)
    if rc not in (0, 1):
        raise ValueError("Cannot establish container presence")
    return rc == 0


def _owned_cid(path: Path) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb", buffering=0) as cidfile:
        info = os.fstat(cidfile.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Invalid worker CID file")
        raw = cidfile.read(66).removesuffix(b"\n")
    if not re.fullmatch(rb"[0-9a-f]{64}", raw):
        raise ValueError("Invalid worker CID")
    return raw.decode("ascii")


def _cleanup(prefix: tuple[str, ...], name: str, cidfile: Path) -> None:
    deadline = monotonic() + CLEANUP_SECONDS
    try:
        cid = _owned_cid(cidfile)
        if cid is not None and _exists(prefix, cid, deadline):
            rc, _ = _podman(prefix, "rm", "--force", "--ignore", "--time=2", cid, deadline=deadline)
            if rc or _exists(prefix, cid, deadline):
                raise ValueError("Worker container cleanup failed")
        # If the caller was interrupted before the CID was published, never
        # delete a container based on name alone; flag suspected leftovers.
        if _exists(prefix, name, deadline):
            raise ValueError("Worker container cleanup unverified")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise WorkerError("CONTAINER_CLEANUP_FAILED") from None


class LinuxWorker:
    """Use only a locally preloaded, full Linux arm64 image ID."""

    def __init__(self, image_id: str):
        self._image_id = image_id

    @property
    def image_id(self) -> str:
        """The exact image ID reviewed by the coordinator."""
        return self._image_id

    def _environment(self) -> dict[str, str]:
        uid = os.getuid()
        if (sys.platform != "linux" or platform.machine() not in ("aarch64", "arm64")
                or uid == 0 or os.geteuid() != uid or os.getegid() != os.getgid()):
            raise WorkerError("UNSUPPORTED_HOST")
        if self._image_id is None or self._image_id == "":
            raise WorkerError("IMAGE_NOT_PINNED")
        if type(self._image_id) is not str or not IMAGE_ID.fullmatch(self._image_id):
            raise WorkerError("INVALID_IMAGE_PIN")
        if not all(os.access(path, os.X_OK) for path in (PODMAN, ENV)):
            raise WorkerError("PODMAN_NOT_INSTALLED")
        return _host_environment(uid)

    def _preflight(self, prefix: tuple[str, ...], deadline: float) -> None:
        info = _probe_json(prefix, "info", "--format=json", reason="PODMAN_PROBE_FAILED", deadline=deadline)
        host = _record(_record(info).get("host"))
        controllers = host.get("cgroupControllers")
        if ((host.get("os"), host.get("arch"), host.get("cgroupVersion")) != ("linux", "arm64", "v2")
                or host.get("serviceIsRemote") is not False or _record(host.get("security")).get("rootless") is not True
                or type(controllers) is not list or not all(name in controllers for name in ("cpu", "memory", "pids"))):
            raise WorkerError("PODMAN_NOT_LOCAL_ROOTLESS_CGROUP2")
        pin = self._image_id
        images = _probe_json(prefix, "image", "inspect", pin, reason="PINNED_IMAGE_UNAVAILABLE", deadline=deadline)
        image = _record(images[0]) if type(images) is list and len(images) == 1 else {}
        if (image.get("Id") not in (pin, pin[7:])
                or (image.get("Os"), image.get("Architecture")) != ("linux", "arm64")):
            raise WorkerError("PINNED_IMAGE_UNAVAILABLE")

    def readiness_reason(self) -> str | None:
        """Check the local Podman runtime and exact image without starting a guest."""
        try:
            with _launcher(self._environment()) as (prefix, _):
                self._preflight(prefix, monotonic() + PROBE_SECONDS)
        except WorkerError as exc:
            return exc.reason
        except OSError:
            return "PODMAN_PROBE_FAILED"
        return None

    @contextmanager
    def command(self, argv: list[str] | tuple[str, ...], *, mounts: tuple[Mount, ...] = (), cwd: str = "/work",
                environment: dict | None = None, timeout: int = 30, interactive: bool = False) -> Iterator[list[str]]:
        """Yield single-use exec argv. Caller must stop/wait its CLI before exiting.

        Use only stable, reviewed source paths; never mount shared state or
        let another process substitute a source before Podman opens it.
        """
        flags, args = _run_flags(argv, mounts, cwd, environment, timeout, interactive)
        with _launcher(self._environment()) as (prefix, root):
            deadline = monotonic() + PROBE_SECONDS
            self._preflight(prefix, deadline)
            name = f"patchtrial-pr-{uuid4().hex}"
            try:
                occupied = _exists(prefix, name, deadline)
            except (OSError, ValueError, subprocess.SubprocessError):
                raise WorkerError("PODMAN_PROBE_FAILED") from None
            if occupied:
                raise WorkerError("CONTAINER_NAME_IN_USE")
            cidfile = root / "cid"
            try:
                yield [*prefix, "run", *RUN_FLAGS, f"--name={name}", f"--cidfile={cidfile}",
                       *flags, "--", self._image_id, *args]
            finally:
                _cleanup(prefix, name, cidfile)
