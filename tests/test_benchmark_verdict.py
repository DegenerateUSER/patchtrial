"""Shared verdict rules for trusted, already captured functional observations."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from patchtrial.benchmark_verdict import evaluate


ROOT = Path(__file__).resolve().parents[1]
BASE, FIX, SEED = "1" * 40, "2" * 40, "3" * 64


def packet():
    return {
        "schema": "patchtrial-functional-comparison/v1",
        "case_id": "filter-page-two",
        "baseline_commit": BASE,
        "reference_commit": FIX,
        "seed_sha256": SEED,
        "expectations": {
            "control": {"page_one": [1, 2]},
            "baseline": {"filtered_rows": [5], "cursor_present": True},
            "fixed": {"filtered_rows": [3, 5], "cursor_present": False},
        },
        "builds": {
            "baseline": {"commit": BASE, "seed_sha256": SEED, "control": {"page_one": [1, 2]},
                         "outcome": {"filtered_rows": [5], "cursor_present": True}},
            "reference": {"commit": FIX, "seed_sha256": SEED, "control": {"page_one": [1, 2]},
                          "outcome": {"filtered_rows": [3, 5], "cursor_present": False}},
        },
    }


def preparation_summary():
    # Match the saved shape with synthetic digests; no report files are needed.
    return {
        "schema": "patchtrial-datasette-vm-pair/v1",
        "case_id": "datasette-1681",
        "scratch_removed": True,
        "status": "PREPARED_NOT_RUN",
        "images": {"baseline": "4" * 64, "reference": "5" * 64},
        "seed_sha256": SEED,
        "comparison_verdicts": {},
    }


class VerdictTests(unittest.TestCase):
    def cli(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pair.json"
            path.write_text(text, encoding="utf-8")
            return subprocess.run([sys.executable, "-m", "patchtrial.benchmark_verdict", str(path)],
                                  cwd=ROOT, capture_output=True, text=True, timeout=10)

    def test_reproduced_and_reference_matches(self):
        result = evaluate(packet())
        self.assertEqual(result["verdict"], "VERIFIED")
        self.assertEqual(result["checks"], {
            "provenance_matches": True, "baseline_control_matches": True,
            "reference_control_matches": True, "baseline_reproduces": True,
            "reference_matches": True,
        })
        self.assertRegex(result["input_sha256"], r"^[0-9a-f]{64}$")
        # Canonical evidence is stable through key ordering / pretty printing.
        self.assertEqual(evaluate(json.loads(json.dumps(packet(), sort_keys=True))), result)

    def test_green_http_does_not_rescue_wrong_user_outcome(self):
        data = packet()
        data["expectations"]["control"]["http_status"] = 200
        for build in data["builds"].values():
            build["control"]["http_status"] = 200
        data["builds"]["reference"]["outcome"] = deepcopy(data["builds"]["baseline"]["outcome"])
        self.assertEqual(evaluate(data)["verdict"], "REJECTED")

    def test_wrong_failure_or_wrong_seed_or_control_cannot_verify(self):
        edits = (
            ("baseline", "outcome", {"filtered_rows": [], "cursor_present": True}),
            ("baseline", "outcome", {"filtered_rows": [3, 5], "cursor_present": False}),
            ("reference", "seed_sha256", "4" * 64),
            ("reference", "commit", "4" * 40),
            ("reference", "control", {"page_one": [2]}),
            ("baseline", "control", {}),
            ("reference", "outcome", {"filtered_rows": [3, 5]}),
            ("reference", "outcome", None),
        )
        for build, field, wrong in edits:
            with self.subTest(build=build, field=field, wrong=wrong):
                data = packet()
                data["builds"][build][field] = wrong
                self.assertEqual(evaluate(data)["verdict"], "HOLD")

    def test_strict_json_types_and_nontrivial_outcome_required(self):
        data = packet()
        data["builds"]["reference"]["outcome"]["cursor_present"] = 0
        self.assertEqual(evaluate(data)["verdict"], "REJECTED")
        data["expectations"]["fixed"] = deepcopy(data["expectations"]["baseline"])
        with self.assertRaisesRegex(ValueError, "differ"):
            evaluate(data)

    def test_direct_call_rejects_non_json_native_values(self):
        for unsupported in ((3, 5), {3: "row"}):
            with self.subTest(unsupported=unsupported):
                data = packet()
                data["builds"]["reference"]["outcome"]["filtered_rows"] = unsupported
                with self.assertRaisesRegex(ValueError, "JSON-native"):
                    evaluate(data)

    def test_unpaired_unicode_surrogates_are_not_valid_evidence_strings(self):
        data = packet()
        for control in (data["expectations"]["control"], *(b["control"] for b in data["builds"].values())):
            control["label"] = "\ud800"
        result = self.cli(json.dumps(data))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("Unicode surrogate", result.stderr)

    def test_deeply_nested_evidence_is_rejected(self):
        value = []
        for _ in range(65):
            value = [value]
        data = packet()
        data["expectations"]["fixed"]["filtered_rows"] = value
        data["builds"]["reference"]["outcome"]["filtered_rows"] = value
        with self.assertRaisesRegex(ValueError, "nesting limit"):
            evaluate(data)

    def test_unrecognized_build_metadata_cannot_verify(self):
        data = packet()
        data["builds"]["reference"]["case_id"] = "different-case"
        result = evaluate(data)
        self.assertEqual(result["verdict"], "HOLD")
        self.assertFalse(result["checks"]["provenance_matches"])

    def test_extra_checks_do_not_make_a_complete_outcome_incomplete(self):
        data = packet()
        data["builds"]["reference"]["outcome"]["extra"] = True
        result = evaluate(data)
        self.assertEqual((result["verdict"], result["reason"]), ("REJECTED", "REFERENCE_OUTCOME_MISMATCH"))
        del data["builds"]["reference"]["outcome"]["filtered_rows"]
        result = evaluate(data)
        self.assertEqual((result["verdict"], result["reason"]), ("HOLD", "REFERENCE_OUTCOME_INCOMPLETE"))

    def test_cli_explains_preparation_only_input_without_a_verdict(self):
        result = self.cli(json.dumps(preparation_summary()))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr.strip(),
            "Benchmark input rejected: PREPARED_NOT_RUN records image preparation only; "
            "pass a captured functional comparison packet",
        )

    def test_cli_preserves_json_validation_before_the_preparation_hint(self):
        data = preparation_summary() | {"case_id": "\ud800"}
        result = self.cli(json.dumps(data))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("Unexpected Unicode surrogate", result.stderr)

    def test_cli_rejects_conflicting_preparation_metadata_without_a_verdict(self):
        prepared = preparation_summary()
        mislabeled = prepared | {
            "status": "VERIFIED",
            "comparison_verdicts": {"comparison": {"exit_code": 0, "verdict": "VERIFIED"}},
        }
        for label, data in (
            ("success labels without observations", mislabeled),
            ("not run with claimed comparison", mislabeled | {"status": prepared["status"]}),
            ("incomplete preparation summary", {key: value for key, value in prepared.items() if key != "images"}),
            ("comparison schema without observations", prepared | {"schema": packet()["schema"]}),
            ("comparison mixed with preparation status", packet() | {"status": prepared["status"]}),
        ):
            with self.subTest(label=label):
                result = self.cli(json.dumps(data))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.strip(),
                                 "Benchmark input rejected: Expected an exact patchtrial-functional-comparison/v1 packet")

    def test_cli_holds_a_comparison_without_reference_observations(self):
        data = packet()
        data["builds"]["reference"]["outcome"] = {}
        result = self.cli(json.dumps(data))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, "")
        verdict = json.loads(result.stdout)
        self.assertEqual((verdict["verdict"], verdict["reason"]), ("HOLD", "REFERENCE_OUTCOME_INCOMPLETE"))

    def test_cli_rejects_duplicate_keys_and_nonfinite_values_inside_a_valid_packet(self):
        valid = json.dumps(packet())
        result = self.cli(valid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "VERIFIED")
        for replacement, error in (
            ('"cursor_present": true, "cursor_present": false', "Duplicate JSON object key"),
            ('"cursor_present": NaN', "Nonfinite JSON number"),
            ('"cursor_present": 1e1000', "Nonfinite JSON number"),
        ):
            with self.subTest(replacement=replacement):
                result = self.cli(valid.replace('"cursor_present": false', replacement, 1))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.strip(), f"Benchmark input rejected: {error}")

    def test_cli_rejects_decimal_literals_that_would_equal_a_different_value(self):
        for literal, rounded in (("1e-400", 0.0), ("0.10000000000000000001", 0.1)):
            with self.subTest(literal=literal):
                data = packet()
                data["expectations"]["baseline"]["numeric"] = 1
                data["builds"]["baseline"]["outcome"]["numeric"] = 1
                data["expectations"]["fixed"]["numeric"] = "REPLACE_WITH_DECIMAL"
                data["builds"]["reference"]["outcome"]["numeric"] = rounded
                text = json.dumps(data).replace('"REPLACE_WITH_DECIMAL"', literal)
                result = self.cli(text)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn("Lossy JSON number", result.stderr)

    def test_cli_handles_round_tripping_decimals_with_a_stable_digest(self):
        data = packet()
        data["expectations"]["baseline"]["numeric"] = 2.5
        data["builds"]["baseline"]["outcome"]["numeric"] = 2.5
        data["expectations"]["fixed"]["numeric"] = 0.1
        data["builds"]["reference"]["outcome"]["numeric"] = 0.1
        compact = self.cli(json.dumps(data))
        exponential = self.cli(json.dumps(data).replace("0.1", "1e-1"))
        self.assertEqual(compact.returncode, 0, compact.stderr)
        self.assertEqual(exponential.returncode, 0, exponential.stderr)
        self.assertEqual(compact.stdout, exponential.stdout)
        data["builds"]["reference"]["outcome"]["numeric"] = 0.10000000000000002
        distinct = self.cli(json.dumps(data))
        self.assertEqual(distinct.returncode, 2, distinct.stderr)
        self.assertEqual(json.loads(distinct.stdout)["verdict"], "REJECTED")
        self.assertNotEqual(json.loads(compact.stdout)["input_sha256"], json.loads(distinct.stdout)["input_sha256"])
