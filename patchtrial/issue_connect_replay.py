"""The only executable public-issue recipe and its fixed local runner."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

from benchmarks.cases import CASES, datasette_observation

from .benchmark_verdict import evaluate, loads_evidence_json
from .fixtures import digest
from .synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, TOOL

CASE_ID = "datasette-1681"
ISSUE_ID = ("simonw/datasette", 1681, 1177101697)
CASE = CASES[CASE_ID]
ROOT = Path(__file__).resolve().parents[1]
LOCK_SHA = "bc29d46ba1d16623800076fb1bce43a8df587b5b915cc509849d70680963df4e"
MAX_CAPTURE = 256 * 1024
TIMEOUT = 60


def known_plan(issue):
    if (issue["repository"], issue["number"], issue["github_id"]) != ISSUE_ID:
        return None
    return {"case_id": CASE_ID, "source": "Reviewed local Datasette #1681 benchmark recipe (not generated from issue text)",
            "baseline_commit": CASE.baseline, "reference_commit": CASE.reference,
            "fixture_sha256": CASE.fixture_sha256, "synapse_sha256": ARTIFACT_SHA256, "lockfile_sha256": LOCK_SHA,
            "expectations": {"control": {"above_two": [5, 6]},
                             "baseline": {"above_three_point_five": [], "above_negative_two": []},
                             "fixed": {"above_three_point_five": [6], "above_negative_two": [2, 3, 4, 5, 6]}},
            "steps": ["Start both pinned builds from the same read-only synthetic SQLite fixture.",
                      "Replay the three fixed filters on both builds through the bundled Synapse tool.",
                      "Compare returned rows to the SQLite oracle and require that the > 2 control is unchanged."]}


def check_capture(capture, plan):
    packet, captures = capture["comparison"], capture["captures"]
    if (capture["schema"] != "patchtrial-synapse-capture/v2" or capture["case_id"] != CASE_ID
            or capture["fixture_sha256"] != plan["fixture_sha256"] or capture["synapse_sha256"] != plan["synapse_sha256"]
            or capture["synapse_cli_version"] != SYNAPSE_VERSION or packet["case_id"] != CASE_ID
            or packet["baseline_commit"] != plan["baseline_commit"] or packet["reference_commit"] != plan["reference_commit"]
            or digest(packet["expectations"]) != digest(plan["expectations"]) or set(captures) != {"baseline", "reference"}):
        raise ValueError("Capture differs from the approved recipe")
    for role in ("baseline", "reference"):
        observed = captures[role]
        calls = observed["calls"]
        if (observed["state"].get("sqlite_unchanged") is not True or len(calls) != len(CASE.steps)
                or any(call["tool"] != TOOL or call["bridge_http"] != 200 for call in calls)):
            raise ValueError("Expected six complete traced reads against unchanged SQLite inputs")
        control, outcome = datasette_observation(calls)
        if digest(control) != digest(packet["builds"][role]["control"]) or digest(outcome) != digest(packet["builds"][role]["outcome"]):
            raise ValueError("Synapse observations do not match the recorded comparison")
    checked = evaluate(packet)
    if digest(checked) != digest(capture["verdict"]):
        raise ValueError("Benchmark verdict is inconsistent")
    before, after = (packet["builds"][label] for label in ("baseline", "reference"))
    return {"status": "VERIFIED" if checked["verdict"] == "VERIFIED" else "HOLD", "reason": checked["reason"],
            "observed": {"baseline": before["outcome"], "reference": after["outcome"], "control": after["control"]},
            "mcp_calls": sum(len(item["calls"]) for item in captures.values())}


async def _bounded_read(stream, maximum):
    result = bytearray()
    while chunk := await stream.read(8192):
        if len(result) + len(chunk) > maximum:
            raise ValueError("Local runner output exceeded the capture limit")
        result.extend(chunk)
    return bytes(result)


@dataclass(frozen=True)
class DatasetteRuntime:
    git_dir: Path
    python: Path

    def __post_init__(self):
        git_dir = self.git_dir.resolve(strict=True)
        python = self.python.absolute()  # Keep the venv entrypoint rather than resolving its symlink.
        if (not git_dir.is_dir() or not (git_dir / "objects").is_dir() or not (git_dir / "HEAD").is_file()
                or not python.is_file() or not os.access(python, os.X_OK)
                or not (python.parent.parent / "pyvenv.cfg").is_file()):
            raise ValueError("Use an explicitly staged Datasette Git repository and trusted venv Python.")
        object.__setattr__(self, "git_dir", git_dir)
        object.__setattr__(self, "python", python)

    async def __call__(self, scratch: Path):
        if sha256((ROOT / "benchmarks/locks/datasette.txt").read_bytes()).hexdigest() != LOCK_SHA:
            raise ValueError("The reviewed runtime lock changed")
        with TemporaryDirectory(prefix="datasette-1681-", dir=scratch) as work:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-E", "-s", "-B", "-m", "benchmarks.run", "--case", CASE_ID,
                "--git-dir", str(self.git_dir), "--app-python", str(self.python), "--scratch", work,
                cwd=ROOT, env={"PATH": os.defpath, "HOME": work, "TMPDIR": work, "TZ": "UTC", "LC_ALL": "C",
                               "PYTHONDONTWRITEBYTECODE": "1", "GIT_TERMINAL_PROMPT": "0"},
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True)
            assert process.stdout is not None and process.stderr is not None
            try:
                async with asyncio.timeout(TIMEOUT):
                    output, _, code = await asyncio.gather(_bounded_read(process.stdout, MAX_CAPTURE),
                                                            _bounded_read(process.stderr, 8192), process.wait())
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    async with asyncio.timeout(4):
                        await process.communicate()
                except (RuntimeError, TimeoutError):
                    pass
                raise
        if code not in (0, 2):
            raise ValueError("Local Datasette benchmark did not produce comparable results")
        capture = loads_evidence_json(output)
        verdict = capture["verdict"]["verdict"]
        if not ((code == 0 and verdict == "VERIFIED") or (code == 2 and verdict in ("HOLD", "REJECTED"))):
            raise ValueError("Local runner exit and verdict disagree")
        return capture
