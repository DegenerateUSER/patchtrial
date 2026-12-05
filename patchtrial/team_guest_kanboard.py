"""Run the fixed Kanboard case inside its sealed, network-disabled worker."""
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmarks import kanboard

from .team_guest import GUEST_TMP, _check_guest, _publish


ARCHIVES = Path("/opt/patchtrial/kanboard/archives")
PHP = Path("/opt/patchtrial/kanboard/php")


def main():
    try:
        _check_guest()
        with TemporaryDirectory(prefix="patchtrial-kanboard-guest-", dir=GUEST_TMP) as directory, redirect_stdout(sys.stderr):
            evidence = kanboard.replay(ARCHIVES, PHP, Path(directory).resolve(), sealed_guest=True, typed_tool=True)
        return _publish(evidence)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        print("Kanboard guest stopped without an evidence envelope", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
