"""Fixed entrypoint for the offline Datasette #1681 Team worker image.

There is no input protocol. The only listener is the replay's internal
IPv4-loopback bridge; the historical app is called in-process by its test client.
"""
from contextlib import redirect_stdout
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmarks.run import MAX_ARCHIVE, git, replay

from .team_worker import ARCHIVE_SHA256, CASE, CASE_ID, GUEST_UID, MAX_GUEST_BYTES


GIT_DIR = Path("/opt/patchtrial/datasette.git")
APP_PYTHON = Path("/opt/patchtrial/app/bin/python")
GUEST_TMP = Path("/tmp")


def _check_guest() -> None:
    if (sys.argv[1:] or sys.platform != "linux" or platform.machine() not in ("aarch64", "arm64")
            or (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (GUEST_UID,) * 4
            or {name for _, name in socket.if_nameindex()} != {"lo"}):
        raise ValueError("Unexpected guest identity or network namespace")


def _publish(evidence) -> int:
    wire = json.dumps(evidence, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
    if len(wire) + 1 > MAX_GUEST_BYTES:
        raise ValueError("Guest envelope exceeds its limit")
    print(wire)
    return 0


def main() -> int:
    try:
        _check_guest()
        with TemporaryDirectory(prefix="patchtrial-team-guest-", dir=GUEST_TMP) as directory, redirect_stdout(sys.stderr):
            scratch = Path(directory).resolve()
            # Both archives must pass before the replay can import Datasette or
            # dispatch a fixture operation. The image's repository is read-only.
            for role, digest in ARCHIVE_SHA256.items():
                archive = git(GIT_DIR, scratch, "archive", "--format=tar", getattr(CASE, role), "--", *CASE.extract)
                if len(archive) > MAX_ARCHIVE or sha256(archive).hexdigest() != digest:
                    raise ValueError("Source archive does not match the reviewed bytes")
            evidence = replay(CASE_ID, GIT_DIR, APP_PYTHON, scratch)
        return _publish(evidence)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        print("Team guest stopped without an evidence envelope", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
