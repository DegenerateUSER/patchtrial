"""Exercise the reviewed Python fixture lane through the real Synapse MCP tool."""
import asyncio
from hashlib import file_digest, sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from patchtrial import repo_repro_runner as runner
from patchtrial.repo_repro import check_trace
from patchtrial.synapse_capture import ARTIFACT, ARTIFACT_SHA256


def plan(reported, control, *, module="sample", symbol="run", method="", values=("wanted", "claimed", "healthy")):
    expected, claimed, healthy = values
    return {
        "kind": "python-json-call/v1",
        "operation": {"module": module, "symbol": symbol, "method": method},
        "checks": [
            {"id": "reported", "input": reported, "expected": expected, "reported": claimed},
            {"id": "control", "input": control, "expected": healthy},
        ],
        "rationale": "Compare two ordinary fixture inputs.",
    }


def observation(step, value):
    return {
        "step": step,
        "tool": "run_benchmark_step",
        "bridge_http": 200,
        "app": {"method": "GET", "path": f"/python-checks/{step}", "status": 200,
                "body": {"status": "RETURNED", "value": value}},
    }


@unittest.skipUnless(sys.platform == "darwin", "requires native macOS Seatbelt")
class RepoReproRunnerTests(unittest.TestCase):
    def test_real_synapse_observes_actual_function_values_in_fresh_processes(self):
        files = {"sample.py": b"""
from math import ceil

calls = 0

def run(value, *, offset):
    global calls
    calls += 1
    print("computing a fixture value")
    return {"calls": calls, "value": ceil(value) + offset}
"""}
        with TemporaryDirectory() as directory:
            scratch = Path(directory)
            trace = asyncio.run(runner.replay(files, {}, ".", plan(
                {"args": [1.5], "kwargs": {"offset": 4}},
                {"args": [3], "kwargs": {"offset": -1}},
            ), scratch))
            self.assertEqual(list(scratch.iterdir()), [])
        self.assertEqual(trace, [observation("reported", {"calls": 1, "value": 6}),
                                 observation("control", {"calls": 1, "value": 2})])

    def test_real_synapse_replays_locked_method_with_separately_staged_dependency(self):
        source = b"""
from fixture_offset import add

class Calculator:
    def __init__(self, base, *, offset):
        self.base = add(base, offset)

    def adjust(self, value, *, shift):
        return add(self.base, value + 2, shift)
"""
        files = {"src/arithmetic/__init__.py": b"", "src/arithmetic/calculator.py": source}
        deps = {"fixture_offset.py": b"def add(*args):\n    return sum(args)\n"}
        constructor = {"args": [1], "kwargs": {"offset": 6}}
        frozen = plan(constructor | {"call_args": [3], "call_kwargs": {"shift": 4}},
                      constructor | {"call_args": [2], "call_kwargs": {"shift": -1}},
                      module="arithmetic.calculator", symbol="Calculator", method="adjust", values=(17, 16, 10))
        with TemporaryDirectory() as directory:
            scratch = Path(directory)
            original = asyncio.run(runner.replay(files, deps, "src", frozen, scratch))
            changed = files | {"src/arithmetic/calculator.py": source.replace(b"value + 2", b"value * 2")}
            candidate = asyncio.run(runner.replay(changed, deps, "src", frozen, scratch))
            self.assertEqual(list(scratch.iterdir()), [])
        self.assertEqual(original, [observation("reported", 16), observation("control", 10)])
        self.assertEqual(candidate, [observation("reported", 17), observation("control", 10)])
        self.assertTrue(check_trace(frozen, original, baseline=True)["qualified"])
        self.assertTrue(check_trace(frozen, candidate, baseline=False)["qualified"])

    def test_missing_dependency_is_captured_as_infrastructure(self):
        files = {"sample.py": b"from fixture_offset import add\ndef run(value): return add(value, 2)\n"}
        frozen = plan({"args": [3], "kwargs": {}}, {"args": [2], "kwargs": {}}, values=(6, 5, 4))
        with TemporaryDirectory() as directory:
            trace = asyncio.run(runner.replay(files, {}, ".", frozen, Path(directory)))
        result = check_trace(frozen, trace, baseline=True)
        self.assertFalse(result["qualified"])
        self.assertEqual([entry["bridge_http"] for entry in trace], [200, 200])
        self.assertEqual([entry["app"]["status"] for entry in trace], [500, 500])
        self.assertEqual([check["status"] for check in result["checks"]], ["INFRASTRUCTURE_ERROR"] * 2)
        self.assertTrue(all("staged sources and dependencies" in check["reason"] for check in result["checks"]))

    def test_exception_and_non_json_output_are_not_assertion_mismatches(self):
        files = {"sample.py": b"""
def run(value):
    if value == 3:
        raise ArithmeticError("fixture arithmetic failure")
    return (value,)
"""}
        frozen = plan({"args": [3], "kwargs": {}}, {"args": [2], "kwargs": {}}, values=(6, 5, 4))
        with TemporaryDirectory() as directory:
            trace = asyncio.run(runner.replay(files, {}, ".", frozen, Path(directory)))
        result = check_trace(frozen, trace, baseline=True)
        self.assertFalse(result["qualified"])
        self.assertEqual([check["status"] for check in result["checks"]], ["INFRASTRUCTURE_ERROR"] * 2)
        self.assertIn("operation raised", result["checks"][0]["reason"])
        self.assertIn("bounded JSON", result["checks"][1]["reason"])

    def test_wall_timeout_is_infrastructure_and_the_control_still_runs(self):
        files = {"sample.py": b"""
from time import sleep

def run(value):
    if value == 3:
        sleep(2)
    return value * 2
"""}
        frozen = plan({"args": [3], "kwargs": {}}, {"args": [2], "kwargs": {}}, values=(6, 5, 4))
        with TemporaryDirectory() as directory, patch.object(runner, "WALL_SECONDS", 1):
            scratch = Path(directory)
            trace = asyncio.run(runner.replay(files, {}, ".", frozen, scratch))
            self.assertEqual(list(scratch.iterdir()), [])
        result = check_trace(frozen, trace, baseline=True)
        self.assertFalse(result["qualified"])
        self.assertEqual([check["status"] for check in result["checks"]], ["INFRASTRUCTURE_ERROR", "PASS"])
        self.assertIn("time limit", result["checks"][0]["reason"])
        self.assertEqual(trace[1], observation("control", 4))

    def test_unavailable_synapse_driver_does_not_return_reproduction_evidence(self):
        files = {"sample.py": b"def run(value): return value + 2\n"}
        frozen = plan({"args": [3], "kwargs": {}}, {"args": [2], "kwargs": {}}, values=(6, 5, 4))
        unavailable = AsyncMock(side_effect=ExceptionGroup("MCP task failed", [OSError("fixture unavailable")]))
        with TemporaryDirectory() as directory, patch.object(runner, "capture_steps", unavailable):
            scratch = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "Synapse"):
                asyncio.run(runner.replay(files, {}, ".", frozen, scratch))
            self.assertEqual(list(scratch.iterdir()), [])

    def test_driver_identity_binds_probed_runtime_and_pinned_artifact(self):
        identity = runner.driver_identity()
        with runner._Python.current().executable.open("rb") as executable:
            self.assertEqual(identity["interpreter_sha256"], file_digest(executable, "sha256").hexdigest())
        self.assertEqual(identity["sandbox"], "macos-seatbelt")
        self.assertEqual(identity["python"], ".".join(map(str, sys.version_info[:3])))
        self.assertEqual(identity["runner_sha256"], sha256(Path(runner.__file__).read_bytes()).hexdigest())
        self.assertEqual(identity["worker_sha256"], sha256(runner.WORKER.read_bytes()).hexdigest())
        self.assertEqual(identity["synapse_sha256"], ARTIFACT_SHA256)
        self.assertEqual(identity["synapse_sha256"], sha256(ARTIFACT.read_bytes()).hexdigest())

    def test_trusted_bootstrap_refuses_to_run_without_native_policy(self):
        python = runner._Python.current()
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runner._layout(root, runner.WORKER.read_bytes())
            work = root / "probe"
            work.mkdir()
            result = subprocess.run(
                [str(python.executable), "-I", "-S", "-B", "-X", "utf8", str(root / "worker.py"),
                 "probe", str(python.executable), str(python.stdlib), str(root), str(work), "."],
                cwd=work, env={"HOME": str(work), "TMPDIR": str(work), "PATH": "", "LC_ALL": "C", "TZ": "UTC"},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=False,
            )
        self.assertEqual(result.returncode, 70)
        self.assertEqual(result.stdout, b"")


class UnsupportedRuntimeTests(unittest.TestCase):
    def test_missing_seatbelt_has_no_driver_fallback(self):
        with TemporaryDirectory() as directory, patch.object(runner, "SANDBOX", Path(directory) / "missing"):
            with self.assertRaisesRegex(RuntimeError, "requires macOS Seatbelt"):
                runner.driver_identity()
