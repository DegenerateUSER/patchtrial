"""Tests for the approved local Kanboard #5376 functional adapter."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from benchmarks import kanboard as oracle
from patchtrial import pr_kanboard
from patchtrial.benchmark_verdict import evaluate


STAGED = Path(__file__).resolve().parents[1] / ".replay" / "inputs"


class KanboardLiveCaptureTests(unittest.TestCase):
    def require_sources(self, *roles):
        if reason := pr_kanboard.readiness_reason():
            self.skipTest(reason)
        if not all((STAGED / pr_kanboard.CASE / f"source-{role}.tar").is_file() for role in roles):
            self.skipTest("The reviewed Kanboard source exports are not staged")

    def test_stock_php_reproduces_the_reset_and_the_fix_preserves_the_estimate(self):
        self.require_sources("base", "fix")
        with TemporaryDirectory(prefix="kanboard-adapter-test-") as folder:
            captures = pr_kanboard.capture_pair(STAGED, Path(folder), "fix")
        verdict, comparison = pr_kanboard.compare_captures("fix", captures)
        self.assertEqual(verdict["verdict"], "VERIFIED")
        self.assertEqual([capture["role"] for capture in captures], ["base", "fix"])
        self.assertEqual(comparison["builds"]["baseline"]["outcome"]["moved_task"][-1], 0)
        self.assertEqual(comparison["builds"]["reference"]["outcome"]["moved_task"][-1], 5)

    def test_same_tree_runs_in_two_processes_and_fails_with_its_own_commit(self):
        self.require_sources("base", "noop")
        with TemporaryDirectory(prefix="kanboard-adapter-test-") as folder:
            runtime = Path(folder).resolve()
            with patch("patchtrial.pr_kanboard.subprocess.Popen", wraps=subprocess.Popen) as launch:
                captures = pr_kanboard.capture_pair(STAGED, runtime, "noop")
            invocations = [(call.args[0], call.kwargs) for call in launch.call_args_list]
            php = [(argv, kwargs) for argv, kwargs in invocations if str(pr_kanboard.PHP) in argv]
            self.assertEqual([argv[-1] for argv, _ in php], ["seed", "move", "move"])
            self.assertEqual(len(invocations), 7)  # One seed, two moves and four independent SQLite queries.
            self.assertEqual(sum("-readonly" in argv for argv, _ in invocations), 4)
            scratch_paths = {Path(kwargs["env"]["TMPDIR"]) for _, kwargs in invocations}
            self.assertEqual(len(scratch_paths), len(invocations))
            for argv, kwargs in invocations:
                self.assertEqual(argv[:3], pr_kanboard._sandbox(Path(kwargs["env"]["TMPDIR"])))
                self.assertIn("(deny network*)", argv[2])
            for argv, kwargs in php:
                scratch = Path(kwargs["env"]["DATA_DIR"])
                self.assertFalse(Path(kwargs["cwd"]).is_relative_to(scratch))
                self.assertFalse(Path(argv[-2]).is_relative_to(scratch))

        baseline, candidate = captures
        self.assertNotEqual(baseline["run_id"], candidate["run_id"])
        self.assertNotEqual(baseline["process_id"], candidate["process_id"])
        # Git export-subst expands APP_VERSION differently for the same Git tree.
        self.assertEqual([c["source_tree_sha256"] for c in captures],
                         [pr_kanboard.SOURCE_TREES[role] for role in ("base", "noop")])
        for field in ("seed_sha256", "before_sql"):
            self.assertEqual(baseline[field], candidate[field])
        self.assertEqual([json.loads(c["php"]["stdout"])["time_estimated"] for c in captures], [0, 0])
        verdict, comparison = pr_kanboard.compare_captures("noop", captures)
        self.assertEqual(verdict, evaluate(comparison))
        self.assertEqual(verdict["verdict"], "REJECTED")  # The PR runner presents non-verified outcomes as HOLD.
        self.assertEqual(verdict["reason"], "REFERENCE_OUTCOME_MISMATCH")
        self.assertEqual(comparison["reference_commit"], NOOP)
        self.assertEqual(comparison["builds"]["reference"]["commit"], NOOP)

    def test_wrong_candidate_archive_fails_before_starting_seed_or_move(self):
        self.require_sources("base")
        with TemporaryDirectory(prefix="kanboard-adapter-test-") as folder:
            runtime = Path(folder) / "runtime"
            runtime.mkdir()
            inputs = Path(folder) / "inputs"
            archives = inputs / pr_kanboard.CASE
            archives.mkdir(parents=True)
            shutil.copyfile(STAGED / pr_kanboard.CASE / "source-base.tar", archives / "source-base.tar")
            (archives / "source-fix.tar").write_bytes(b"not the reviewed export")
            with patch("patchtrial.pr_kanboard.subprocess.Popen") as launch:
                with self.assertRaisesRegex(ValueError, "fix archive differs"):
                    pr_kanboard.capture_pair(inputs, runtime, "fix")
            launch.assert_not_called()


NOOP = "4215cbf24deb953dee9874ad52a22e0ddbbf7513"
FIX_EXPORT = "a2892fef4798cabed85ba9361145ba070ce287457acecc0d05056c71304c3fff"


def _raw(state):
    return json.dumps(state) + "\n"


def _sql(state):
    return {"raw": _raw(state), "state": state}


def _php(estimate):
    stdout = _raw({"moved": True, "task_id": 1, "column_id": 2, "time_estimated": estimate})
    return {"transport": "local-php-cli", "exit_code": 0, "stdout": stdout,
            "stdout_sha256": sha256(stdout.encode()).hexdigest()}


def _evidence(candidate="fix"):
    """Offline test inputs only; real app execution is covered separately."""
    captures = []
    for pid, role in enumerate(("base", candidate), start=1):
        seed = oracle.reviewed_seed()
        expectations = oracle.reviewed_expectations()["fixed" if role == "fix" else "baseline"]
        moved = deepcopy(seed) | {"tasks": [expectations["moved_task"], deepcopy(seed["tasks"][1])],
                                  "timers": expectations["timers"], "subtasks": expectations["subtasks"]}
        commit, archive = pr_kanboard.PINS[role]
        captures.append({"role": role, "commit": commit, "archive_sha256": archive,
                         "source_tree_sha256": pr_kanboard.SOURCE_TREES[role],
                         "run_id": str(pid) * 32, "process_id": pid, "seed_sha256": "c" * 64,
                         "fixture_inputs": dict(pr_kanboard.FIXTURE_INPUTS),
                         "php": _php(moved["tasks"][0][-1]), "before_sql": _sql(seed), "after_sql": _sql(moved)})
    return captures


class KanboardOfflineTests(unittest.TestCase):
    def test_review_seals_fixed_operation_pins_without_loading_fixtures_or_php(self):
        with (patch("patchtrial.pr_kanboard.oracle.read_regular") as read,
              patch("patchtrial.pr_kanboard.subprocess.Popen") as launch):
            fix = pr_kanboard.review_description("fix")
            noop = pr_kanboard.review_description("noop")
        read.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(fix["case_id"], "kanboard-5376")
        self.assertEqual(fix["baseline_commit"], oracle.BASELINE)
        self.assertEqual(fix["baseline_archive_sha256"], oracle.ARCHIVES["baseline"])
        self.assertEqual(fix["reference_commit"], oracle.REFERENCE)
        self.assertEqual(fix["candidate_archive_sha256"], FIX_EXPORT)
        self.assertNotEqual(FIX_EXPORT, oracle.ARCHIVES["reference"])
        self.assertEqual(noop["reference_commit"], NOOP)
        self.assertEqual(noop["candidate_archive_sha256"],
                         "4190c106f32448ef870b30c4e590dfe80974c043046fc3b69a982bf716fbe32f")
        self.assertEqual(fix["fixture_inputs"], {k: oracle.INPUTS[k] for k in ("kanboard-5376.php", "kanboard-5376.sql")})
        self.assertEqual(fix["assertions"], oracle.reviewed_expectations())
        self.assertIsNone(fix["worker"]["image_id"])
        self.assertEqual(fix["execution_scope"]["tool"], "move_task_and_capture_estimate")
        self.assertEqual(noop["execution_scope"]["steps"], ["base", "noop"])
        self.assertEqual(fix["execution_scope"]["arguments"], {"task_id": 1, "column_id": 2})
        for value in fix["execution_scope"]["arguments"].values():
            self.assertIs(type(value), int)

    def test_missing_php_is_reported_without_starting_a_process(self):
        with TemporaryDirectory(prefix="kanboard-adapter-test-") as folder:
            with (patch("patchtrial.pr_kanboard.platform.system", return_value="Darwin"),
                  patch("patchtrial.pr_kanboard.platform.machine", return_value="arm64"),
                  patch("patchtrial.pr_kanboard.SANDBOX", Path(sys.executable)),
                  patch("patchtrial.pr_kanboard.PHP", Path(folder) / "missing"),
                  patch("patchtrial.pr_kanboard.subprocess.Popen") as launch):
                self.assertEqual(pr_kanboard.readiness_reason(), "KANBOARD_PHP_UNAVAILABLE")
        launch.assert_not_called()

    def test_cancellation_does_not_touch_inputs(self):
        stop = Event()
        stop.set()
        with (patch("patchtrial.pr_kanboard.oracle.read_regular") as read,
              patch("patchtrial.pr_kanboard.subprocess.Popen") as launch):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                unused = Path("unused")
                pr_kanboard.capture_pair(unused, unused, "fix", stop=stop)
        read.assert_not_called()
        launch.assert_not_called()

    def test_expired_capture_budget_does_not_launch_a_process(self):
        with (patch("patchtrial.pr_kanboard.monotonic", side_effect=[0, 30]),
              patch("patchtrial.pr_kanboard.subprocess.Popen") as launch):
            with self.assertRaisesRegex(RuntimeError, "time limit"):
                pr_kanboard.capture_pair(STAGED, Path("unused"), "fix")
        launch.assert_not_called()

    def test_offline_comparison_recomputes_the_actual_candidate_without_resources(self):
        for candidate in ("fix", "noop"):
            with self.subTest(candidate=candidate):
                captures = json.loads(json.dumps(_evidence(candidate)))
                with (patch("patchtrial.pr_kanboard.oracle.read_regular") as read,
                      patch("patchtrial.pr_kanboard.subprocess.Popen") as launch):
                    verdict, packet = pr_kanboard.compare_captures(candidate, captures)
                read.assert_not_called()
                launch.assert_not_called()
                self.assertEqual(verdict, evaluate(packet))
                self.assertEqual(verdict["verdict"], "VERIFIED" if candidate == "fix" else "REJECTED")
                self.assertEqual(packet["reference_commit"], captures[1]["commit"])
                self.assertEqual(packet["builds"]["reference"]["commit"], captures[1]["commit"])

    def test_tampered_provenance_is_rejected(self):
        for field, bad_value in {
            "role": "noop", "commit": NOOP, "archive_sha256": "0" * 64, "fixture_inputs": {},
            "process_id": True, "run_id": "not-a-run-id", "source_tree_sha256": "not-a-sha256",
            "seed_sha256": "0" * 64, "unexpected": None,
        }.items():
            with self.subTest(field=field):
                captures = _evidence()
                captures[1][field] = bad_value
                with self.assertRaises(ValueError):
                    pr_kanboard.compare_captures("fix", captures)

    def test_independent_run_and_process_are_required(self):
        for field in ("run_id", "process_id"):
            with self.subTest(field=field):
                captures = _evidence()
                captures[1][field] = captures[0][field]
                with self.assertRaises(ValueError):
                    pr_kanboard.compare_captures("fix", captures)

    def test_noop_source_digest_must_match_its_pinned_export(self):
        captures = _evidence("noop")
        captures[1]["source_tree_sha256"] = captures[0]["source_tree_sha256"]
        with self.assertRaises(ValueError):
            pr_kanboard.compare_captures("noop", captures)

    def test_php_envelope_must_match_raw_output(self):
        for field, bad_value in {"exit_code": False, "stdout_sha256": "0" * 64, "transport": "http"}.items():
            with self.subTest(field=field):
                captures = _evidence()
                captures[1]["php"][field] = bad_value
                with self.assertRaises(ValueError):
                    pr_kanboard.compare_captures("fix", captures)

    def test_php_readback_must_agree_with_actual_sqlite(self):
        captures = _evidence()
        captures[1]["php"] = _php(0)
        with self.assertRaisesRegex(ValueError, "PHP readback disagrees"):
            pr_kanboard.compare_captures("fix", captures)

    def test_sqlite_state_must_match_raw_output_before_and_after(self):
        for phase in ("before_sql", "after_sql"):
            with self.subTest(phase=phase):
                captures = _evidence()
                captures[1][phase]["state"]["tasks"][1][-1] = 90
                with self.assertRaises(ValueError):
                    pr_kanboard.compare_captures("fix", captures)

    def test_malformed_sqlite_rows_are_not_functional_results(self):
        captures = _evidence()
        state = captures[1]["after_sql"]["state"]
        state["timers"] = [[1, 1, True, 1, 1]]
        captures[1]["after_sql"] = _sql(state)
        with self.assertRaises(ValueError):
            pr_kanboard.compare_captures("fix", captures)

    def test_valid_changed_control_is_a_functional_hold(self):
        captures = _evidence()
        state = captures[1]["after_sql"]["state"]
        state["tasks"][1][-1] = 90
        captures[1]["after_sql"] = _sql(state)
        verdict, _ = pr_kanboard.compare_captures("fix", captures)
        self.assertEqual(verdict["reason"], "CONTROL_MISMATCH")
