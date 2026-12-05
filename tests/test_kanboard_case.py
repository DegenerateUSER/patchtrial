"""Outcome contract for the curated Kanboard task-move comparison."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from patchtrial.benchmark_verdict import evaluate


def seed_state():
    return {
        "integrity": "ok",
        "tasks": [[1, 1, 1, 1, "Track migration", 5], [2, 1, 1, 1, "Unrelated estimate", 9]],
        "subtasks": [],
        "timers": [],
        "rules": [
            [1, 1, "task.move.column", "\\Kanboard\\Action\\SubtaskTimerMoveTaskColumn", "column_id", "2"],
            [1, 1, "task.move.column", "\\Kanboard\\Action\\SubtaskTimerMoveTaskColumn", "subtask", "Automatic timer"],
        ],
    }


def moved_state(estimate):
    state = seed_state()
    state["tasks"][0][2] = 2
    state["tasks"][0][5] = estimate
    state["subtasks"] = [[1, 1, 1, "Automatic timer", 1, 0]]
    state["timers"] = [[1, 1, 1, 1, 1]]
    return state


def move_stdout(estimate):
    return json.dumps({"moved": True, "task_id": 1, "column_id": 2, "time_estimated": estimate}) + "\n"


class KanboardContractTests(unittest.TestCase):
    def test_successful_move_with_lost_estimate_is_not_a_fix(self):
        from benchmarks.kanboard import comparison

        seed = seed_state()
        baseline = (move_stdout(0), moved_state(0))
        fixed = (move_stdout(5), moved_state(5))
        good = comparison("a" * 64, seed, baseline, fixed)
        self.assertEqual(evaluate(good)["verdict"], "VERIFIED")
        bad = comparison("a" * 64, seed, baseline, baseline)
        self.assertEqual(evaluate(bad)["reason"], "REFERENCE_OUTCOME_MISMATCH")

    def test_php_readback_must_agree_with_sqlite(self):
        from benchmarks.kanboard import comparison

        with self.assertRaisesRegex(ValueError, "PHP readback disagrees"):
            comparison("a" * 64, seed_state(), (move_stdout(0), moved_state(0)),
                       (move_stdout(5), moved_state(0)))

    def test_unrelated_task_and_timer_are_checked(self):
        from benchmarks.kanboard import comparison

        baseline = (move_stdout(0), moved_state(0))
        missing_timer = moved_state(5)
        missing_timer["timers"] = []
        bad = comparison("a" * 64, seed_state(), baseline, (move_stdout(5), missing_timer))
        self.assertEqual(evaluate(bad)["reason"], "REFERENCE_OUTCOME_MISMATCH")
        changed_control = moved_state(5)
        changed_control["tasks"][1][5] = 8
        hold = comparison("a" * 64, seed_state(), baseline, (move_stdout(5), changed_control))
        self.assertEqual(evaluate(hold)["reason"], "CONTROL_MISMATCH")

    def test_baseline_non_reproduction_holds(self):
        from benchmarks.kanboard import comparison

        fixed = (move_stdout(5), moved_state(5))
        packet = comparison("a" * 64, seed_state(), fixed, fixed)
        self.assertEqual(evaluate(packet)["reason"], "EXPECTED_FAILURE_NOT_REPRODUCED")

    def test_seed_contract_rejects_missing_rule_or_boolean_estimate(self):
        from benchmarks.kanboard import comparison

        original = seed_state()
        for transform in (lambda seed: seed["rules"].pop(),
                          lambda seed: seed["tasks"][0].__setitem__(5, True)):
            with self.subTest(transform=transform):
                seed = copy.deepcopy(original)
                transform(seed)
                with self.assertRaisesRegex(ValueError, "Unexpected Kanboard seed"):
                    comparison("a" * 64, seed, (move_stdout(0), moved_state(0)),
                               (move_stdout(5), moved_state(5)))

    def test_wrong_archive_is_rejected_before_extraction(self):
        from benchmarks.kanboard import extract_reviewed_archive

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "baseline.tar"
            archive.write_bytes(b"not the reviewed archive")
            dest = root / "build"
            with self.assertRaisesRegex(ValueError, "archive differs"):
                extract_reviewed_archive(archive, dest, "baseline")
            self.assertFalse(dest.exists())

    def test_cli_reports_archive_failure_without_a_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archives = root / "archives"
            archives.mkdir()
            (archives / "baseline.tar").write_bytes(b"not a pinned archive")
            result = subprocess.run([
                sys.executable, "-B", "-m", "benchmarks.kanboard", "--archive-dir", str(archives),
                "--scratch", str(root), "--php", sys.executable,
            ], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"baseline archive differs", result.stderr)
            self.assertEqual(list(root.iterdir()), [archives])

    def test_replay_publishes_cli_capture_without_app_http(self):
        from benchmarks import kanboard

        states = {b"seed": seed_state(), b"baseline": moved_state(0), b"reference": moved_state(5)}
        php_stdout = {role: move_stdout(estimate).replace("\n", " \r\n").encode("utf-8")
                      for role, estimate in (("baseline", 0), ("reference", 5))}

        def run_local(command, *, cwd, env, stdout, **_):
            if command[0] == "/usr/bin/sqlite3":
                state = states[Path(command[-1]).read_bytes()]
                raw = json.dumps(state).encode("utf-8")
            else:
                db = Path(env["DATA_DIR"]) / "db.sqlite"
                if command[-1] == "seed":
                    db.write_bytes(b"seed")
                    raw = b'{"seeded": true}\n'
                else:
                    db.write_bytes(cwd.name.encode("ascii"))
                    raw = php_stdout[cwd.name]
            stdout.write(raw)
            return subprocess.CompletedProcess(command, 0)

        async def capture(steps, _):
            return [{"step": step, "tool": "run_benchmark_step", "bridge_http": 200,
                     "app": json.loads(operation().encode())} for step, operation in steps.items()]

        # Keep replay, subprocess-byte handling and envelope encoding real without starting a server or PHP.
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(kanboard, "extract_reviewed_archive", side_effect=lambda _, __, role: kanboard.ARCHIVES[role]),
              patch.object(subprocess, "run", side_effect=run_local),
              patch("patchtrial.synapse_capture.capture_steps", side_effect=capture)):
            evidence = kanboard.replay(Path(folder), Path(sys.executable), Path(folder))

        self.assertEqual(evidence["verdict"]["verdict"], "VERIFIED")
        self.maxDiff = None
        for role, raw in php_stdout.items():
            self.assertEqual(evidence["captures"][role]["calls"], [{
                "step": "move-task", "tool": "run_benchmark_step", "bridge_http": 200,
                "cli": {"transport": "local-php-cli", "exit_code": 0, "stdout": raw.decode("utf-8"),
                        "stdout_sha256": sha256(raw).hexdigest()},
            }])
        self.assertEqual(evidence["schema"], "patchtrial-kanboard-cli-capture/v1")
