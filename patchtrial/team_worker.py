"""Run and independently compare the reviewed Team functional cases.

The local image pin is an operator trust decision. Digest/role consistency and
comparison of observations do not authenticate a guest or attest to isolation.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import re
import selectors
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
import time

from benchmarks.cases import CASES, datasette_observation
from benchmarks.run import HERE, numeric_expectations

from .benchmark_verdict import SCHEMA as COMPARISON_SCHEMA, evaluate
from .synapse_capture import ARTIFACT, ARTIFACT_SHA256, SYNAPSE_VERSION, TOOL
from .team_config import KANBOARD_CASE_ID


CASE_ID = "datasette-1681"
GUEST_MODULES = {CASE_ID: "patchtrial.team_guest", KANBOARD_CASE_ID: "patchtrial.team_guest_kanboard"}
CAPTURE_SCHEMA = "patchtrial-synapse-capture/v2"
CASE = CASES[CASE_ID]
# Reviewed Git archive bytes from the retained #1681 replay, in role order.
ARCHIVE_SHA256 = {
    "baseline": "92d35e101311d4a3fed06c0b1d0746dfc2d8dac7613bfb262a52e2bbe5f8a985",
    "reference": "2484e033f7e228bbdf2a6a0e656c3f82d22689756b77b8b0a00f95c9a6475112",
}
HEX_256 = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
PODMAN = "/usr/bin/podman"
PREFLIGHT_SECONDS = 8
PREFLIGHT_BYTES = 64 * 1024
CLEANUP_SECONDS = 8
HOST_RUN_SECONDS = 85
GUEST_RUN_SECONDS = 90
MAX_GUEST_BYTES = 256 * 1024
GUEST_UID = 10000
GUEST_WORKDIR = "/opt/patchtrial/code"
GUEST_PYTHON = "/opt/patchtrial/runner/bin/python"
RUN_FLAGS = (
    "--rm", "--pull=never", "--platform=linux/arm64", "--network=none", "--no-hosts",
    "--hostname=patchtrial", "--read-only", "--read-only-tmpfs=false", "--image-volume=ignore",
    "--http-proxy=false", "--unsetenv-all", f"--user={GUEST_UID}:{GUEST_UID}", "--cap-drop=ALL",
    "--security-opt=no-new-privileges", "--pid=private", "--ipc=private", "--uts=private", "--cgroupns=private",
    "--cgroups=enabled", "--memory=512m", "--memory-swap=512m", "--pids-limit=64", "--cpus=1",
    f"--timeout={GUEST_RUN_SECONDS}", "--stop-timeout=2", "--log-driver=none", "--no-healthcheck",
    "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777", f"--workdir={GUEST_WORKDIR}",
    f"--entrypoint={GUEST_PYTHON}",
)
_REASONS = frozenset({
    "HOST_ORACLE_UNAVAILABLE", "PROVENANCE_MISMATCH", "TOOL_CALL_MISMATCH", "APP_OBSERVATION_MISMATCH",
    "UNSUPPORTED_HOST", "IMAGE_NOT_PINNED", "INVALID_IMAGE_PIN", "INVALID_TEAM_ID", "PODMAN_NOT_INSTALLED",
    "ROOTLESS_RUNTIME_UNAVAILABLE", "PODMAN_PROBE_FAILED", "PODMAN_NOT_LOCAL_ROOTLESS_CGROUP2",
    "PINNED_IMAGE_UNAVAILABLE", "CONTAINER_NAME_IN_USE", "WORKER_BUSY", "WORKER_CANCELLED", "WORKER_TIMEOUT",
    "STDOUT_LIMIT", "PODMAN_CALL_FAILED", "PODMAN_CLI_CLEANUP_FAILED", "CONTAINER_CLEANUP_FAILED",
    "GUEST_PROCESS_FAILED", "INVALID_GUEST_ENVELOPE",
})


class WorkerError(RuntimeError):
    """A public reason code, never child output, paths, or exception text."""

    def __init__(self, reason: str = "WORKER_ERROR"):
        self.reason = reason if type(reason) is str and reason in _REASONS else "WORKER_ERROR"
        super().__init__(self.reason)


def _valid_pin(value: object) -> bool:
    return type(value) is str and IMAGE_ID.fullmatch(value) is not None


def _oracle() -> tuple[dict, dict]:
    """Build a fresh SQLite seed from reviewed host bytes, not guest input."""
    try:
        sql = (HERE / "fixtures" / CASE.fixture).read_bytes()
        if (sha256(sql).hexdigest() != CASE.fixture_sha256
                or sha256(ARTIFACT.read_bytes()).hexdigest() != ARTIFACT_SHA256):
            raise WorkerError("HOST_ORACLE_UNAVAILABLE")
        with TemporaryDirectory(prefix="patchtrial-team-oracle-") as directory:
            seed = Path(directory).resolve() / "seed.db"
            with closing(sqlite3.connect(seed)) as db:
                db.executescript(sql.decode("utf-8"))
                db.commit()
                rows = dict(db.execute("SELECT id, value FROM adjusted ORDER BY id"))
            return numeric_expectations(seed), rows
    except (OSError, ValueError, sqlite3.Error):
        raise WorkerError("HOST_ORACLE_UNAVAILABLE") from None


def review_case(image_id: str | None, case_id: str = CASE_ID) -> dict:
    if case_id == KANBOARD_CASE_ID:
        from .team_kanboard import review_case as review_kanboard

        return review_kanboard(image_id)
    if case_id != CASE_ID:
        raise ValueError("Unknown team case")
    assertions, _ = _oracle()
    return {
        "case_id": CASE_ID, "baseline_commit": CASE.baseline, "reference_commit": CASE.reference,
        "assertions": assertions,
        "execution_scope": {"tool": TOOL, "steps": list(CASE.steps),
                            "operation": "Read the seeded fixture with the three reviewed numeric filters on each build."},
        "worker": {"kind": "podman-rootless-linux-arm64", "image_id": image_id if _valid_pin(image_id) else None,
                   "schema": CAPTURE_SCHEMA},
    }


def _record(value: object) -> dict:
    return value if type(value) is dict else {}


def _provenance(envelope: dict) -> tuple[dict, str]:
    if (envelope.get("schema"), envelope.get("case_id"), envelope.get("fixture_sha256"),
            envelope.get("synapse_cli_version"), envelope.get("synapse_sha256")) != (
                CAPTURE_SCHEMA, CASE_ID, CASE.fixture_sha256, SYNAPSE_VERSION, ARTIFACT_SHA256):
        raise WorkerError("PROVENANCE_MISMATCH")
    comparison = _record(envelope.get("comparison"))
    captures, builds = _record(envelope.get("captures")), _record(comparison.get("builds"))
    seed = comparison.get("seed_sha256")
    if (type(seed) is not str or HEX_256.fullmatch(seed) is None or captures.keys() != ARCHIVE_SHA256.keys()
            or builds.keys() != ARCHIVE_SHA256.keys() or comparison.get("schema") != COMPARISON_SCHEMA
            or comparison.get("case_id") != CASE_ID):
        raise WorkerError("PROVENANCE_MISMATCH")
    # SQLite file serialization need not match between host and guest. The two
    # roles must report the same per-run seed used by this pinned SQL fixture.
    for role, archive in ARCHIVE_SHA256.items():
        commit = getattr(CASE, role)
        capture, build = _record(captures[role]), _record(builds[role])
        if (comparison.get(f"{role}_commit") != commit or build.get("commit") != commit
                or build.get("seed_sha256") != seed or capture.get("source_archive_sha256") != archive
                or _record(capture.get("state")).get("sqlite_unchanged") is not True):
            raise WorkerError("PROVENANCE_MISMATCH")
    return captures, seed


def _tool_calls(calls: object) -> list:
    if type(calls) is not list or len(calls) != len(CASE.steps):
        raise WorkerError("TOOL_CALL_MISMATCH")
    for call, step in zip(calls, CASE.steps, strict=True):
        if (type(call) is not dict or call.keys() != {"step", "tool", "bridge_http", "app"}
                or (call["step"], call["tool"]) != (step, TOOL)
                or type(call["bridge_http"]) is not int or call["bridge_http"] != 200):
            raise WorkerError("TOOL_CALL_MISMATCH")
    return calls


def _observations(calls: list, rows: dict) -> tuple[dict, dict, list]:
    # Project only the reviewed evidence fields; don't publish app diagnostics,
    # other body metadata, or anything from the guest's derived comparison.
    projected = []
    for call in calls:
        app = _record(call["app"])
        body = _record(app.get("body"))
        reported = body.get("rows")
        if (app.keys() != {"method", "path", "status", "body"} or type(app["status"]) is not int
                or not {"ok", "truncated", "next", "next_url"} <= body.keys()
                or type(reported) is not list or len(reported) > len(rows)):
            raise WorkerError("APP_OBSERVATION_MISMATCH")
        for row in reported:
            if (type(row) is not dict or row.keys() != {"id", "value"} or type(row["id"]) is not int
                    or type(row["value"]) not in (int, float) or row["value"] != rows.get(row["id"])):
                raise WorkerError("APP_OBSERVATION_MISMATCH")
        selected = {key: body[key] for key in ("ok", "truncated", "next", "next_url")}
        selected["rows"] = [dict(row) for row in reported]
        projected.append({**call, "app": {**app, "body": selected}})
    try:
        control, outcome = datasette_observation(projected)
    except ValueError:
        raise WorkerError("APP_OBSERVATION_MISMATCH") from None
    return control, outcome, projected


def verify_job(envelope: dict, case_id: str = CASE_ID) -> dict:
    """Dispatch by the reviewed case and independently compare the guest observations."""
    if case_id == KANBOARD_CASE_ID:
        from .team_kanboard import verify_job as verify_kanboard

        return verify_kanboard(envelope)
    if case_id != CASE_ID:
        raise ValueError("Unknown team case")
    checks = {"provenance_matches": False, "tool_calls_match": False, "app_observations_valid": False}
    try:
        captures, seed = _provenance(_record(envelope))
        checks["provenance_matches"] = True
        calls = {role: _tool_calls(capture.get("calls")) for role, capture in captures.items()}
        checks["tool_calls_match"] = True
        expected, rows = _oracle()
        packet = {"schema": COMPARISON_SCHEMA, "case_id": CASE_ID, "baseline_commit": CASE.baseline,
                  "reference_commit": CASE.reference, "seed_sha256": seed, "expectations": expected, "builds": {}}
        observed = {}
        for role, archive in ARCHIVE_SHA256.items():
            control, outcome, records = _observations(calls[role], rows)
            packet["builds"][role] = {"commit": getattr(CASE, role), "seed_sha256": seed,
                                      "control": control, "outcome": outcome}
            observed[role] = {"source_archive_sha256": archive, "calls": records, "state": {"sqlite_unchanged": True}}
        checks["app_observations_valid"] = True
        result = evaluate(packet)
    except WorkerError as exc:
        return {"status": "HOLD", "reason": exc.reason, "checks": checks, "evidence": {}}
    return {
        "status": "VERIFIED" if result["verdict"] == "VERIFIED" else "HOLD", "reason": result["reason"],
        "checks": checks | result["checks"],
        "evidence": {"schema": "patchtrial-team-verification-evidence/v1", "case_id": CASE_ID,
                     "fixture_sha256": CASE.fixture_sha256, "synapse_cli_version": SYNAPSE_VERSION,
                     "synapse_sha256": ARTIFACT_SHA256, "captures": observed, "comparison": packet},
    }


def _parse_json(raw: bytes, reason: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("Non-finite JSON number")
        return value

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=finite, parse_float=finite)
    except (ValueError, RecursionError):
        raise WorkerError(reason) from None


def _check_stop(stop: Event | None) -> None:
    if stop is not None and stop.is_set():
        raise WorkerError("WORKER_CANCELLED")


def _command(argv: tuple[str, ...], *, env: dict[str, str], deadline: float, limit: int,
             stop: Event | None = None) -> tuple[int, bytes]:
    """Sample attached stdout while the CLI runs; never retain diagnostic stderr."""
    _check_stop(stop)
    if time.monotonic() >= deadline:
        raise WorkerError("WORKER_TIMEOUT")
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 cwd="/", env=env, close_fds=True, start_new_session=True)
        stdout = child.stdout
        assert stdout is not None  # Popen was given PIPE, not an inherited FD.
        try:
            result = bytearray()
            with selectors.DefaultSelector() as io:
                io.register(stdout, selectors.EVENT_READ)
                while True:
                    _check_stop(stop)
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise WorkerError("WORKER_TIMEOUT")
                    tick = min(left, 0.05)
                    if not io.get_map():
                        rc = child.poll()
                        if rc is not None:
                            return rc, bytes(result)
                        if stop is None:
                            time.sleep(tick)
                        else:
                            stop.wait(tick)
                        continue
                    for key, _ in io.select(tick):
                        chunk = os.read(key.fd, min(8192, limit + 1 - len(result)))
                        if not chunk:
                            io.unregister(key.fd)
                        else:
                            result.extend(chunk)
                            if len(result) > limit:
                                raise WorkerError("STDOUT_LIMIT")
        finally:
            stdout.close()
            if child.poll() is None:
                try:
                    child.kill()  # Only our CLI; clean the container by owned CID separately.
                    child.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    raise WorkerError("PODMAN_CLI_CLEANUP_FAILED") from None
    except OSError:
        raise WorkerError("PODMAN_CALL_FAILED") from None


def _podman_environment(uid: int) -> dict[str, str]:
    from pwd import getpwuid

    runtime = f"/run/user/{uid}"
    try:
        home = getpwuid(uid).pw_dir
        directory = Path(runtime).lstat()
        if (not os.path.isabs(home) or not stat.S_ISDIR(directory.st_mode)
                or directory.st_uid != uid or stat.S_IMODE(directory.st_mode) != 0o700):
            raise WorkerError("ROOTLESS_RUNTIME_UNAVAILABLE")
    except (KeyError, OSError):
        raise WorkerError("ROOTLESS_RUNTIME_UNAVAILABLE") from None
    # Use the dedicated account's standard local store and runtime directory;
    # don't accept proxies, Podman connections, modules or other environment overrides.
    return {"HOME": home, "XDG_RUNTIME_DIR": runtime, "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


@contextmanager
def _local_podman(environment: dict[str, str]):
    with TemporaryDirectory(prefix="patchtrial-team-podman-") as directory:
        root = Path(directory).resolve()
        hooks, mounts, conf = (root / name for name in ("hooks", "mounts.conf", "containers.conf"))
        hooks.mkdir(mode=0o700)
        mounts.touch(mode=0o600, exist_ok=False)
        conf.touch(mode=0o600, exist_ok=False)
        env = {**environment, "CONTAINERS_CONF": str(conf), "TMPDIR": str(root)}
        prefix = (PODMAN, "--remote=false", f"--hooks-dir={hooks}", f"--default-mounts-file={mounts}")

        def call(*args: str, deadline: float, limit: int = PREFLIGHT_BYTES, stop: Event | None = None):
            return _command((*prefix, *args), env=env, deadline=deadline, limit=limit, stop=stop)

        yield call, root


def _exists(call, identifier: str, deadline: float, stop: Event | None = None) -> bool:
    rc, _ = call("container", "exists", identifier, deadline=deadline, stop=stop)
    if rc not in (0, 1):
        raise WorkerError("PODMAN_PROBE_FAILED")
    return rc == 0


def _owned_cid(path: Path) -> str | None:
    # Only the owning Podman invocation can write this file in our private
    # host scratch. It is neither mounted into the guest nor named by the caller.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise WorkerError("CONTAINER_CLEANUP_FAILED")
        raw = stream.read(66).removesuffix(b"\n")
    if re.fullmatch(rb"[0-9a-f]{64}", raw) is None:
        raise WorkerError("CONTAINER_CLEANUP_FAILED")
    return raw.decode("ascii")


class PodmanWorker:
    """Local rootless Linux/arm64 adapter; one deterministic slot per team/store."""

    def __init__(self, image_id: str | None, team_id: str, case_id: str = CASE_ID, *, shared_slot: bool = False):
        self._image_id = image_id
        self._case_id = case_id
        self._guest_module = GUEST_MODULES.get(case_id)
        if self._guest_module is None:
            raise ValueError("Unknown team case")
        self._lock = Lock()
        self._name = ""
        self._slots: tuple[str, ...] = ()
        if type(team_id) is str and 0 < len(team_id) <= 256:
            try:
                fingerprint = sha256(team_id.encode("utf-8")).hexdigest()[:24]
                common = f"patchtrial-team-{fingerprint}"
                legacy = {recipe: f"patchtrial-team-{recipe}-{fingerprint}" for recipe in GUEST_MODULES}
                self._name = common if shared_slot else legacy[case_id]
                # Detect leftovers from either config version without ever
                # trying to remove a slot not owned by the current run.
                self._slots = (self._name, *(name for name in (common, *legacy.values()) if name != self._name))
            except UnicodeError:
                pass

    def _environment(self) -> dict[str, str]:
        if sys.platform != "linux" or platform.machine() not in ("aarch64", "arm64"):
            raise WorkerError("UNSUPPORTED_HOST")
        uid = os.getuid()
        if uid == 0 or os.geteuid() != uid:
            raise WorkerError("UNSUPPORTED_HOST")
        if self._image_id is None:
            raise WorkerError("IMAGE_NOT_PINNED")
        if not _valid_pin(self._image_id):
            raise WorkerError("INVALID_IMAGE_PIN")
        if not self._name:
            raise WorkerError("INVALID_TEAM_ID")
        if not os.access(PODMAN, os.X_OK):
            raise WorkerError("PODMAN_NOT_INSTALLED")
        return _podman_environment(uid)

    def _preflight(self, call, stop: Event | None = None) -> None:
        deadline = time.monotonic() + PREFLIGHT_SECONDS
        rc, data = call("info", "--format=json", deadline=deadline, stop=stop)
        if rc != 0:
            raise WorkerError("PODMAN_PROBE_FAILED")
        host = _record(_record(_parse_json(data, "PODMAN_PROBE_FAILED")).get("host"))
        controllers = host.get("cgroupControllers")
        if ((host.get("os"), host.get("arch"), host.get("cgroupVersion")) != ("linux", "arm64", "v2")
                or host.get("serviceIsRemote") is not False or _record(host.get("security")).get("rootless") is not True
                or type(controllers) is not list or not all(name in controllers for name in ("cpu", "memory", "pids"))):
            raise WorkerError("PODMAN_NOT_LOCAL_ROOTLESS_CGROUP2")
        pin = self._image_id
        assert pin is not None  # Only called after _environment validated the full local image ID.
        rc, data = call("image", "inspect", pin, deadline=deadline, stop=stop)
        if rc != 0:
            raise WorkerError("PINNED_IMAGE_UNAVAILABLE")
        images = _parse_json(data, "PINNED_IMAGE_UNAVAILABLE")
        image = _record(images[0]) if type(images) is list and len(images) == 1 else {}
        # Both Podman encodings are full IDs, not aliases or truncated prefixes.
        if (image.get("Id") not in (pin, pin[7:])
                or (image.get("Os"), image.get("Architecture")) != ("linux", "arm64")):
            raise WorkerError("PINNED_IMAGE_UNAVAILABLE")
        if self._case_id == KANBOARD_CASE_ID:
            from benchmarks.kanboard import TYPED_CAPTURE_SCHEMA

            labels = _record(image.get("Labels"))
            if (labels.get("io.patchtrial.case"), labels.get("io.patchtrial.kanboard.capture")) != (
                    self._case_id, TYPED_CAPTURE_SCHEMA):
                raise WorkerError("PINNED_IMAGE_UNAVAILABLE")
        if any(_exists(call, name, deadline, stop) for name in self._slots):
            raise WorkerError("CONTAINER_NAME_IN_USE")

    def status(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {"status": "UNAVAILABLE", "reason": "WORKER_BUSY"}
        try:
            with _local_podman(self._environment()) as (call, _):
                self._preflight(call)
        except WorkerError as exc:
            return {"status": "UNAVAILABLE", "reason": exc.reason}
        except OSError:
            return {"status": "UNAVAILABLE", "reason": "PODMAN_PROBE_FAILED"}
        finally:
            self._lock.release()
        return {"status": "READY", "reason": "READY"}

    def observe(self, run_id: str, stop: Event) -> dict:
        # The run identifier is managed by the caller; it never enters argv,
        # container environment, or any host/guest file name.
        del run_id
        _check_stop(stop)
        if not self._lock.acquire(blocking=False):
            raise WorkerError("WORKER_BUSY")
        try:
            with _local_podman(self._environment()) as (call, root):
                self._preflight(call, stop)
                result = self._run(call, root, stop)
            _check_stop(stop)
            return result
        except OSError:
            raise WorkerError("PODMAN_CALL_FAILED") from None
        finally:
            self._lock.release()

    def _run(self, call, root: Path, stop: Event) -> dict:
        pin = self._image_id
        assert pin is not None
        _check_stop(stop)
        cidfile = root / "cid"
        try:
            rc, output = call("run", *RUN_FLAGS, f"--name={self._name}", f"--cidfile={cidfile}",
                              pin, "-B", "-m", self._guest_module, deadline=time.monotonic() + HOST_RUN_SECONDS,
                              limit=MAX_GUEST_BYTES, stop=stop)
        finally:
            # Use a separate cleanup budget and ignore stop until absence is
            # checked. Never remove by name, including after a launch race.
            self._cleanup(call, cidfile)
        _check_stop(stop)
        if rc != 0:
            raise WorkerError("GUEST_PROCESS_FAILED")
        envelope = _parse_json(output, "INVALID_GUEST_ENVELOPE")
        if type(envelope) is not dict:
            raise WorkerError("INVALID_GUEST_ENVELOPE")
        return envelope

    def _cleanup(self, call, cidfile: Path) -> None:
        deadline = time.monotonic() + CLEANUP_SECONDS
        try:
            cid = _owned_cid(cidfile)
            if cid is not None and _exists(call, cid, deadline):
                rc, _ = call("rm", "--force", "--ignore", "--time=2", cid, deadline=deadline)
                if rc != 0 or _exists(call, cid, deadline):
                    raise WorkerError("CONTAINER_CLEANUP_FAILED")
            # --rm and conmon provide a fallback, not a hard-kill guarantee.
            # If the CLI died before publishing its CID, leave any occupied slot
            # untouched; readiness will refuse to reuse it until operator review.
            if _exists(call, self._name, deadline):
                raise WorkerError("CONTAINER_CLEANUP_FAILED")
        except (OSError, WorkerError):
            raise WorkerError("CONTAINER_CLEANUP_FAILED") from None
