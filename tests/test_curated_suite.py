"""Serial suite reporting for the built-in, trusted historical cases."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.cases import CASES, linkding_expectations
from patchtrial.benchmark_verdict import SCHEMA, evaluate


def suite_module():
    try:
        from benchmarks import suite
    except ImportError as exc:
        raise AssertionError("The curated serial suite is not implemented") from exc
    return suite


def sample_capture(case_id, change=None):
    case = CASES[case_id]
    if case.app == "linkding":
        expected = linkding_expectations()
    else:
        expected = {"control": {"above_two": [5, 6]},
                    "baseline": {"above_three_point_five": [], "above_negative_two": []},
                    "fixed": {"above_three_point_five": [6], "above_negative_two": [2, 3, 4, 5, 6]}}
    seed = "a" * 64
    packet = {"schema": SCHEMA, "case_id": case_id, "baseline_commit": case.baseline,
              "reference_commit": case.reference, "seed_sha256": seed, "expectations": expected,
              "builds": {role: {"commit": getattr(case, role), "seed_sha256": seed,
                                "control": deepcopy(expected["control"]),
                                "outcome": deepcopy(expected[outcome])}
                         for role, outcome in (("baseline", "baseline"), ("reference", "fixed"))}}
    if change is not None:
        change(packet)
    return {"schema": "patchtrial-synapse-capture/v2", "case_id": case_id,
            "comparison": packet, "verdict": evaluate(packet)}


def read_report(output):
    return json.loads((output / "summary.json").read_bytes())


class CuratedSuiteTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.output = self.root / "out"
        self.args = ["--linkding-git-dir", str(self.root / "linkding.git"),
                     "--linkding-python", str(self.root / "linkding-env/bin/python"),
                     "--datasette-git-dir", str(self.root / "datasette.git"),
                     "--datasette-python", str(self.root / "datasette-env/bin/python"),
                     "--scratch", str(self.root), "--output-dir", str(self.output)]

    def test_setup_failure_does_not_erase_or_skip_the_next_case(self):
        m = suite_module()
        seen = []

        def replay(case_id, repo, python, scratch):
            seen.append(case_id)
            self.assertEqual(scratch, self.root)
            self.assertEqual(repo.name, CASES[case_id].app + ".git")
            self.assertEqual(python.parent.parent.name, CASES[case_id].app + "-env")
            self.assertEqual(read_report(self.output)["cases"][case_id]["status"], "RUNNING")
            if case_id == "linkding-1372":
                raise m.SetupError("Missing reviewed source")
            return sample_capture(case_id)

        with patch.object(m, "run_case", replay):
            self.assertEqual(m.main(self.args), 1)
        self.assertEqual(seen, ["linkding-1372", "datasette-1681"])
        summary = read_report(self.output)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["counts"]["SETUP_FAILED"], 1)
        self.assertEqual(summary["counts"]["VERIFIED"], 1)
        self.assertEqual(summary["cases"]["linkding-1372"]["diagnostic"], "Missing reviewed source")
        verified = summary["cases"]["datasette-1681"]
        captured = (self.output / verified["evidence_file"]).read_bytes()
        self.assertEqual(verified["evidence_sha256"], sha256(captured).hexdigest())
        self.assertEqual(json.loads(captured), sample_capture("datasette-1681"))

    def test_explicit_case_selection_runs_once_with_only_its_app_inputs(self):
        m = suite_module()
        case = "datasette-3003"
        args = [*self.args[4:], "--case", case, "--case", case]
        with patch.object(m, "run_case", return_value=sample_capture(case)) as replay:
            self.assertEqual(m.main(args), 0)
        replay.assert_called_once_with(case, self.root / "datasette.git",
                                       self.root / "datasette-env/bin/python", self.root)
        summary = read_report(self.output)
        self.assertEqual(summary["order"], [case])
        self.assertEqual(summary["counts"]["VERIFIED"], 1)

    def test_non_reproduction_and_rejected_reference_are_not_successes(self):
        m = suite_module()

        def replay(case_id, _repo, _python, _scratch):
            def change(packet):
                if case_id == "linkding-1372":
                    packet["builds"]["baseline"]["outcome"] = packet["expectations"]["fixed"]
                else:
                    packet["builds"]["reference"]["outcome"] = packet["expectations"]["baseline"]
            return sample_capture(case_id, change)

        with patch.object(m, "run_case", replay):
            self.assertEqual(m.main(self.args), 2)
        summary = read_report(self.output)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["counts"]["NOT_REPRODUCED"], 1)
        self.assertEqual(summary["counts"]["REJECTED"], 1)
        self.assertEqual(summary["counts"]["VERIFIED"], 0)
        first = summary["cases"]["linkding-1372"]
        self.assertEqual(first["verdict_reason"], "EXPECTED_FAILURE_NOT_REPRODUCED")
        self.assertTrue((self.output / first["evidence_file"]).is_file())

    def test_mismatched_verdict_cannot_be_counted_as_verified(self):
        m = suite_module()

        def replay(case_id, _repo, _python, _scratch):
            if case_id == "linkding-1372":
                raise RuntimeError("Fixture worker stopped")
            output = sample_capture(case_id)
            output["comparison"]["builds"]["reference"]["outcome"] = output["comparison"]["expectations"]["baseline"]
            return output

        with patch.object(m, "run_case", replay):
            self.assertEqual(m.main(self.args), 1)
        summary = read_report(self.output)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["counts"]["RUNTIME_FAILED"], 2)
        self.assertEqual(summary["counts"]["VERIFIED"], 0)
        self.assertEqual(list(self.output.iterdir()), [self.output / "summary.json"])

    def test_unexpected_adapter_error_is_recorded_before_trying_the_next_case(self):
        m = suite_module()

        def replay(case_id, _repo, _python, _scratch):
            if case_id == "linkding-1372":
                raise TypeError("Unexpected fixture worker output")
            return sample_capture(case_id)

        with patch.object(m, "run_case", replay):
            self.assertEqual(m.main(self.args), 1)
        summary = read_report(self.output)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["counts"]["RUNTIME_FAILED"], 1)
        self.assertEqual(summary["counts"]["VERIFIED"], 1)
        self.assertIn("Unexpected fixture worker output", summary["cases"]["linkding-1372"]["diagnostic"])

    def test_evidence_storage_failure_leaves_an_incomplete_run(self):
        m = suite_module()

        def replay(case_id, _repo, _python, _scratch):
            (self.output / f"{case_id}.json").mkdir()
            return sample_capture(case_id)

        with patch.object(m, "run_case", side_effect=replay) as run_case:
            self.assertEqual(m.main(self.args), 1)
            self.assertEqual(run_case.call_count, 1)
        summary = read_report(self.output)
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["counts"]["VERIFIED"], 0)
        self.assertEqual(summary["counts"]["RUNNING"], 1)
        self.assertEqual(summary["counts"]["PENDING"], 1)

    def test_interrupt_leaves_unfinished_cases_visible(self):
        m = suite_module()
        with patch.object(m, "run_case", side_effect=KeyboardInterrupt):
            self.assertEqual(m.main(self.args), 130)
        summary = read_report(self.output)
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["counts"]["INTERRUPTED"], 1)
        self.assertEqual(summary["counts"]["PENDING"], 1)
        self.assertEqual(sum(summary["counts"].values()), summary["total"])

    def test_existing_run_directory_is_never_reused(self):
        m = suite_module()
        self.output.mkdir()
        original = self.output / "summary.json"
        original.write_bytes(b"previous-run\n")
        with patch.object(m, "run_case") as run_case:
            self.assertEqual(m.main(self.args), 1)
            run_case.assert_not_called()
        self.assertEqual(original.read_bytes(), b"previous-run\n")
