"""One fixed synthetic vfkit proof. Never runs a PatchTrial candidate or app."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

VFKIT = Path("/opt/homebrew/bin/vfkit")
VFKIT_SHA = "684f6132645a5092914ad03c5702778e104666ec50975d6c4afae952f3655dfb"
GO = Path("/opt/homebrew/bin/go")
KERNEL_SHA = "0c57da85c644612106cba32d3528151c73b752ad72eb0f20b898f677406e5e65"
KERNEL_SIZE = 37_732_288
GUEST_SOURCE_SHA = "5f792f984258207f787d5ada1ba3a4d065d8ebd3b5cdf83398c5960f1820c043"
GUEST_ELF_SHA = "6e7f894b9d9e5c3afa69aca864792ec8aff0b49592c2506f92dffc8b58f2e0db"
INITRAMFS_SHA = "103c28a2f464ee2f76f711bf6fde9839c80af906f5bf8b22e4495c67491db216"
PREFIX = b"PATCHTRIAL_VM_RESULT "
ERROR_MARKER = b"PATCHTRIAL_VM_ERROR "
MAX_SERIAL = 262_144
BOOT_DEADLINE = 35.0
STALL_DEADLINE = 1.5
MEM_MIN_KIB = 393_216
MEM_MAX_KIB = 524_288
MEM_MAX_SPREAD_KIB = 64
TRIALS = (("normal", "normal"), ("stall", "stall"), ("fresh", "normal"))
EXPECTED = {
    "system": "Linux", "machine": "aarch64", "cpus": 1,
    "interfaces": ["lo"], "virtio_ids": [3], "diskless": True,
    "host_canary_absent": True, "guest_fixture_read": True,
    "local_tcp4": True, "local_tcp6": True,
    "off_guest_tcp4": "ENETUNREACH", "off_guest_tcp6": "ENETUNREACH",
    "workspace_bytes": 1_048_576, "workspace_initially_empty": True,
    "workspace_write_ok": True, "workspace_limit_enforced": True,
}


class Cancellation:
    """Latch catchable signals; never interrupt acquisition or release of a child."""

    def __init__(self):
        self.signum: int | None = None
        self.live_pid: int | None = None
        self.finished = False

    def request(self, signum, _frame):
        if not self.finished and self.signum is None:
            self.signum = signum

    def check(self):
        if self.signum is not None:
            raise KeyboardInterrupt

    def finish(self):
        # Finalization follows all result I/O. Honor signals latched before it.
        self.finished = True
        self.check()


class ReapError(RuntimeError):
    """Keep the private inputs rather than deleting them beneath a live VM."""


def _fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate guest field: {key}")
        result[key] = value
    return result


def _strict_equal(value, expected):
    if type(value) is not type(expected):
        return False
    if type(expected) is list:
        return len(value) == len(expected) and all(
            _strict_equal(a, b) for a, b in zip(value, expected, strict=True)
        )
    return value == expected


def parse_serial(data: bytes, mode: str, token: str) -> dict:
    if len(data) > MAX_SERIAL or ERROR_MARKER in data:
        raise ValueError("Guest reported an error or exceeded the serial budget")
    lines = [line for line in data.splitlines(keepends=True) if line.startswith(PREFIX)]
    if len(lines) != 1 or not lines[0].endswith(b"\n"):
        raise ValueError("Expected exactly one complete guest result")
    if mode not in ("normal", "stall") or not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Unknown synthetic test mode or run token")
    expected = EXPECTED | {"mode": mode, "phase": "passed" if mode == "normal" else "held", "nonce": token}
    try:
        record = json.loads(lines[0][len(PREFIX):], object_pairs_hook=_fields)
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("Invalid guest result") from exc
    if type(record) is not dict or set(record) != set(expected) | {"mem_kib"}:
        raise ValueError("Guest result fields are incomplete or unexpected")
    for key, wanted in expected.items():
        if not _strict_equal(record[key], wanted):
            raise ValueError(f"Guest observation failed: {key} = {record[key]!r}")
    if type(record["mem_kib"]) is not int or not MEM_MIN_KIB <= record["mem_kib"] <= MEM_MAX_KIB:
        raise ValueError("Guest memory observation is outside the expected band")
    return record


def check_exit(mode: str, record: dict | None, returncode: int | None, deadline: bool) -> None:
    if record is not None and record.get("mode") == mode:
        if mode == "normal" and record.get("phase") == "passed" and returncode == 0 and not deadline:
            return
        if mode == "stall" and record.get("phase") == "held" and deadline and returncode in (-15, -9):
            return
    raise ValueError(f"Unexpected VM termination: mode={mode}, returncode={returncode}, host_deadline={deadline}")


def command(kernel: Path, initrd: Path, serial: Path, mode: str, token: str, canary: Path) -> list[str]:
    if mode not in ("normal", "stall") or not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Unknown synthetic test mode or run token")
    if not all(p.is_absolute() and not any(c in str(p) for c in "\r\n\0,") for p in (kernel, initrd, serial, canary)):
        raise ValueError("VM input paths must be absolute and free of device separators")
    if len(str(canary).encode()) > 496:
        raise ValueError("Synthetic canary path is too long")
    cmdline = (
        "console=hvc0 loglevel=4 panic=1 rdinit=/init "
        f"patchtrial.mode={mode} patchtrial.nonce={token} patchtrial.canary={str(canary).encode().hex()}"
    )
    return [str(VFKIT), "--cpus", "1", "--memory", "512", "--restful-uri", "none://",
            "--device", f"virtio-serial,logFilePath={serial}", "--kernel", str(kernel),
            "--initrd", str(initrd), "--kernel-cmdline", cmdline]


def initramfs(elf: bytes) -> bytes:
    archive = bytearray()

    def entry(name, mode, payload=b"", major=0, minor=0):
        filename = name.encode("ascii") + b"\0"
        fields = (len(archive) + 1, mode, 0, 0, 1, 0, len(payload), 0, 0, major, minor, len(filename), 0)
        archive.extend(b"070701" + "".join(f"{number:08x}" for number in fields).encode())
        archive.extend(filename)
        archive.extend(b"\0" * (-len(archive) % 4))
        archive.extend(payload)
        archive.extend(b"\0" * (-len(archive) % 4))

    entry("dev", stat.S_IFDIR | 0o755)
    entry("dev/console", stat.S_IFCHR | 0o600, major=5, minor=1)
    for folder in ("proc", "sys", "workspace"):
        entry(folder, stat.S_IFDIR | 0o755)
    entry("fixture.txt", stat.S_IFREG | 0o444, b"PatchTrial synthetic guest fixture v1\n")
    entry("init", stat.S_IFREG | 0o755, elf)
    entry("TRAILER!!!", 0)
    return bytes(archive)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pinned_bytes(path: Path, digest: str, limit: int, label: str, *, allow_link: bool = False) -> bytes:
    info = path.stat() if allow_link else path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise ValueError(f"Not a bounded regular {label} file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) != info.st_size or _sha(data) != digest:
        raise ValueError(f"Pinned {label} hash mismatch")
    return data


def private_scratch(path: Path) -> Path:
    owner = os.geteuid()
    path = path.resolve(strict=True)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(path)):
        raise ValueError("Scratch path contains a control character")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077:
        raise ValueError("Scratch must be private and owned by the invoking user")
    chain = (path, *path.parents)
    for folder in chain:
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, owner) or info.st_mode & 0o022:
            raise ValueError(f"Untrusted scratch ancestor: {folder}")
    if sys.platform == "darwin":
        # macOS ACLs can extend POSIX permissions. Reject all allow entries;
        # the standard home-directory deny-delete entries are harmless here.
        listing = subprocess.check_output(["/bin/ls", "-lde", *(str(folder) for folder in chain)],
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=5)
        acl_lines = [line for line in listing.splitlines() if line.startswith((b" ", b"\t"))]
        if any(not re.fullmatch(rb"[ \t]+[0-9]+: .+ deny [^ ]+", line) or b" allow " in line for line in acl_lines):
            raise ValueError("Scratch path has an unsupported ACL")
    return path


def check_launch(kernel: Path, initrd: Path) -> None:
    _pinned_bytes(kernel, KERNEL_SHA, KERNEL_SIZE, "kernel")
    _pinned_bytes(initrd, INITRAMFS_SHA, 12_010_000, "initramfs")
    _pinned_bytes(VFKIT, VFKIT_SHA, 40_000_000, "vfkit", allow_link=True)


def remove_scratch(work: Path, cancellation: Cancellation) -> None:
    if cancellation.live_pid is not None:
        raise ReapError(f"VM PID {cancellation.live_pid} not reaped; scratch retained at {work}")
    shutil.rmtree(work)


def _read_serial(path: Path) -> bytes:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_SERIAL + 1)
    except FileNotFoundError:
        return b""
    if len(data) > MAX_SERIAL:
        raise ValueError("VM serial output exceeded its budget")
    return data


def _stop(proc, signals: dict, started: float) -> int:
    try:
        if proc.poll() is None:
            proc.terminate()
            signals["term_elapsed_s"] = round(time.monotonic() - started, 3)
            try:
                return proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                signals["kill_elapsed_s"] = round(time.monotonic() - started, 3)
        return proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired) as exc:
        rc = proc.poll()
        if rc is not None:
            return rc
        raise ReapError(f"Could not reap owned VM PID {proc.pid}") from exc


def run_vm(work: Path, output: Path, kernel: Path, initrd: Path, mode: str, env: dict,
           cancellation: Cancellation) -> dict:
    cancellation.check()
    if cancellation.live_pid is not None:
        raise ReapError("Cannot start a VM while an owned child is unreaped")
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o700)
    token = secrets.token_hex(16)
    canary = work / "host-only.txt"
    canary_data = b"Synthetic host-only canary " + secrets.token_bytes(24)
    canary.write_bytes(canary_data)
    serial = work / "serial.log"
    args = command(kernel, initrd, serial, mode, token, canary)
    (output / "argv.json").write_text(json.dumps(args, indent=2) + "\n")
    started = time.monotonic()
    marker_at = None
    deadline_requested = False
    owned_pid = None
    rc = None
    signals: dict[str, float | None] = {"term_elapsed_s": None, "kill_elapsed_s": None}
    try:
        with (output / "vfkit.log").open("xb") as vf_log:
            check_launch(kernel, initrd)
            cancellation.check()
            proc = subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    stdout=vf_log, stderr=subprocess.STDOUT, start_new_session=True)
            cancellation.live_pid = owned_pid = proc.pid
            try:
                while proc.poll() is None:
                    cancellation.check()
                    data = _read_serial(serial)
                    if PREFIX in data and any(line.startswith(PREFIX) and line.endswith(b"\n")
                                              for line in data.splitlines(keepends=True)):
                        parse_serial(data, mode, token)
                        if marker_at is None:
                            marker_at = time.monotonic()
                    if ERROR_MARKER in data:
                        raise ValueError("Synthetic guest reported a failure; see serial.log")
                    now = time.monotonic()
                    if mode == "stall" and marker_at is not None and now >= marker_at + STALL_DEADLINE:
                        deadline_requested = True
                        break
                    if now - started >= BOOT_DEADLINE:
                        raise ValueError("VM reached the overall deadline without the required termination")
                    time.sleep(0.05)
            finally:
                rc = _stop(proc, signals, started)
                cancellation.live_pid = None
    finally:
        hit_deadline = deadline_requested and signals["term_elapsed_s"] is not None
        (output / "host.json").write_text(json.dumps({
            "pid": owned_pid, "returncode": rc, "host_deadline": hit_deadline,
            "marker_seen_live": marker_at is not None, "elapsed_s": round(time.monotonic() - started, 3),
            "marker_elapsed_s": None if marker_at is None else round(marker_at - started, 3),
            "cancel_signal": cancellation.signum, "reaped": owned_pid is not None and cancellation.live_pid is None,
            **signals,
        }, indent=2) + "\n")
        raw = _read_serial(serial)
        (output / "serial.log").write_bytes(raw)
    cancellation.check()
    record = parse_serial(raw, mode, token)
    check_exit(mode, record, rc, hit_deadline)
    if canary.read_bytes() != canary_data:
        raise ValueError("Synthetic host canary changed")
    return record


def summarize_runs(runs: list[dict]) -> dict:
    if len(runs) != len(TRIALS):
        raise ValueError("Expected normal, stall and fresh guest observations")
    modes = [mode for _, mode in TRIALS]
    for run, mode in zip(runs, modes, strict=True):
        if run.get("mode") != mode or run.get("phase") != ("held" if mode == "stall" else "passed"):
            raise ValueError("Unexpected guest run order or phase")
    if len({run["nonce"] for run in runs}) != len(TRIALS):
        raise ValueError("Guest run tokens are not distinct")
    ignored = {"mode", "phase", "nonce", "mem_kib"}
    observations = [{k: v for k, v in run.items() if k not in ignored} for run in runs]
    if observations != [observations[0]] * len(TRIALS):
        raise ValueError("Fresh guest isolation observations did not agree")
    # Linux usable memory can differ by a few reserved pages between boots.
    # Keep every raw value, enforce the fixed VM ceiling and a narrow spread.
    memory = [run["mem_kib"] for run in runs]
    if (any(type(value) is not int or not MEM_MIN_KIB <= value <= MEM_MAX_KIB for value in memory)
            or max(memory) - min(memory) > MEM_MAX_SPREAD_KIB):
        raise ValueError("Fresh guest usable-memory measurements are inconsistent")
    return {"schema": "patchtrial-synthetic-vm-proof/v1", "scratch_removed": True,
            "observations": observations[0], "run_modes": modes,
            "guest_mem_kib_by_run": dict(zip((name for name, _ in TRIALS), memory, strict=True))}


def verify(kernel_input: Path, scratch: Path, output: Path, cancellation: Cancellation) -> dict:
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise ValueError("Use the native macOS arm64 interpreter")
    scratch = private_scratch(scratch)
    kernel_data = _pinned_bytes(kernel_input, KERNEL_SHA, KERNEL_SIZE, "kernel")
    if len(kernel_data) != KERNEL_SIZE or kernel_data[56:60] != b"ARMd":
        raise ValueError("Pinned arm64 kernel header or size mismatch")
    reviewed_source = _pinned_bytes(Path(__file__).with_name("guest.go"), GUEST_SOURCE_SHA, 32_000, "guest source")
    cancellation.check()
    output.mkdir(mode=0o700)
    work = Path(tempfile.mkdtemp(prefix="patchtrial-worker.", dir=scratch))
    try:
        kernel = work / "Image"
        kernel.write_bytes(kernel_data)
        initrd = work / "guest.cpio"
        guest_source = work / "guest.go"
        guest_source.write_bytes(reviewed_source)
        guest_elf = work / "probe"
        home = work / "home"
        home.mkdir(mode=0o700)
        env = {"HOME": str(home), "TMPDIR": str(work), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        build_env = env | {
            "CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "arm64", "GOENV": "off",
            "GOTOOLCHAIN": "local", "GO111MODULE": "off", "GOPROXY": "off",
            "GOSUMDB": "off", "GOTELEMETRY": "off", "GOCACHE": str(work / "go-cache"),
            "GOPATH": str(work / "go-path"), "GOMAXPROCS": "2",
        }
        with (output / "build.log").open("xb") as build_log:
            subprocess.run([str(GO), "version"], cwd=work, env=build_env, stdout=build_log,
                           stderr=subprocess.STDOUT, check=True, timeout=10)
            cancellation.check()
            subprocess.run([str(GO), "build", "-trimpath", "-buildvcs=false", "-ldflags=-buildid=",
                            "-o", str(guest_elf), str(guest_source)], cwd=work, env=build_env,
                           stdout=build_log, stderr=subprocess.STDOUT, check=True, timeout=90)
        cancellation.check()
        elf = _pinned_bytes(guest_elf, GUEST_ELF_SHA, 12_000_000, "guest ELF")
        if len(elf) < 64 or elf[:6] != b"\x7fELF\x02\x01" or int.from_bytes(elf[18:20], "little") != 183:
            raise ValueError("Guest build did not produce a bounded arm64 ELF")
        initrd_data = initramfs(elf)
        initrd.write_bytes(initrd_data)
        (output / "inputs.json").write_text(json.dumps({
            "kernel_sha256": KERNEL_SHA, "vfkit_sha256": VFKIT_SHA,
            "guest_source_sha256": _sha(guest_source.read_bytes()), "guest_elf_sha256": _sha(elf),
            "initramfs_sha256": _sha(initrd_data), "configured_vcpus": 1, "configured_mem_mib": 512,
        }, indent=2) + "\n")
        runs = [run_vm(work / name, output / name, kernel, initrd, mode, env, cancellation) for name, mode in TRIALS]
    finally:
        remove_scratch(work, cancellation)
    if work.exists():
        raise ValueError("Disposable VM work directory still exists")
    return summarize_runs(runs)


def _publish_summary(output: Path, summary: dict, cancellation: Cancellation) -> None:
    target = output / "summary.json"
    staged = output / ".summary.pending"
    installed = accepted = False
    stream = staged.open("x", encoding="utf-8")
    try:
        try:
            with stream:
                json.dump(summary, stream, indent=2)
                stream.write("\n")
            cancellation.check()
            # Install complete JSON without replacing a pre-existing result.
            os.link(staged, target)
            installed = True
        finally:
            staged.unlink()
        cancellation.finish()
        accepted = True
    finally:
        if installed and not accepted:
            target.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", required=True, type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    cancellation = Cancellation()
    original = {sig: signal.signal(sig, cancellation.request) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        summary = verify(args.kernel, args.scratch, args.output.absolute(), cancellation)
        cancellation.check()
        _publish_summary(args.output.absolute(), summary, cancellation)
    except KeyboardInterrupt:
        print("Synthetic VM proof interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, ReapError, subprocess.SubprocessError) as exc:
        print(f"Synthetic VM proof stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in original.items():
            signal.signal(sig, handler)
    print("Synthetic VM proof passed: normal, host-enforced deadline, fresh normal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
