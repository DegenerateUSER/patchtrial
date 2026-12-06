"""Contract for the shipped synthetic samples and the official offline verifier."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from patchtrial.fixtures import digest
from patchtrial.offline_receipt import verify_receipt
from patchtrial.run_store import receipt_text


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "frontend" / "public" / "judge-samples"
GENERATOR = ROOT / "scripts" / "generate_judge_samples.py"
CASES = {
    "kanboard-fixed": ("kanboard-5376", "VERIFIED"),
    "datasette-fixed": ("datasette-1681", "VERIFIED"),
    "kanboard-noop": ("kanboard-5376", "HOLD"),
}
OBSERVATIONS = {
    "kanboard-fixed": "| Saved estimate | 0 h | 5 h |",
    "datasette-fixed": "| Greater than 3.5 | No rows | 6 |",
    "kanboard-noop": "| Saved estimate | 0 h | 0 h |",
}


def run_python(*args):
    return subprocess.run([sys.executable, "-B", *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=15)


def verify_cli(path, checksum):
    return run_python("-m", "patchtrial", "verify-receipt", path, "--sha256", checksum, "--format", "markdown")


def manifest_at(directory):
    return json.loads((directory / "manifest.json").read_bytes())


def bundle_bytes(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir()}


class JudgeSamplesTests(unittest.TestCase):
    def generate_to(self, directory):
        completed = run_python(GENERATOR, "--output-dir", directory)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_generation_produces_three_offline_verifiable_receipts(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "judge-samples"
            self.generate_to(output)
            manifest = manifest_at(output)
            self.assertEqual(manifest.keys(), {"samples"})
            self.assertEqual([entry["id"] for entry in manifest["samples"]], list(CASES))
            for entry in manifest["samples"]:
                sample_id = entry["id"]
                with self.subTest(sample=sample_id):
                    self.assertEqual(entry.keys(), {"id", "file", "sha256", "verdict", "markdown"})
                    self.assertTrue(all(type(value) is str for value in entry.values()))
                    self.assertEqual(entry["file"], f"{sample_id}.json")
                    raw = (output / entry["file"]).read_bytes()
                    self.assertEqual(entry["sha256"], sha256(raw).hexdigest())
                    checked = verify_receipt(raw, entry["sha256"])
                    self.assertEqual((checked.case_id, checked.verdict), CASES[sample_id])
                    self.assertEqual(entry["verdict"], checked.verdict)
                    failures = {key for key, passed in checked.checks.items() if passed is not True}
                    self.assertEqual(failures, {"reference_matches"} if sample_id == "kanboard-noop" else set())

    def test_shipped_bundle_matches_independent_regeneration(self):
        with TemporaryDirectory() as directory:
            first, second = (Path(directory) / name for name in ("first", "second"))
            self.generate_to(first)
            self.generate_to(second)
            expected = {"manifest.json"} | {f"{sample}.{ext}" for sample in CASES for ext in ("json", "md")}
            shipped = bundle_bytes(SAMPLES)
            self.assertEqual(set(shipped), expected)
            self.assertEqual(bundle_bytes(first), bundle_bytes(second))
            self.assertEqual(bundle_bytes(first), shipped)

    def test_check_reports_byte_drift_without_rewriting(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            self.generate_to(output)
            match = run_python(GENERATOR, "--output-dir", output, "--check")
            self.assertEqual(match.returncode, 0, match.stderr)
            altered = output / "kanboard-fixed.json"
            altered.write_bytes(altered.read_bytes() + b"\n")
            before = bundle_bytes(output)
            drift = run_python(GENERATOR, "--output-dir", output, "--check")
            self.assertNotEqual(drift.returncode, 0)
            self.assertIn("kanboard-fixed.json", drift.stderr)
            self.assertEqual(bundle_bytes(output), before)

    def test_downloadable_draft_labels_synthetic_and_preserves_canonical_verifier_output(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            self.generate_to(output)
            for entry in manifest_at(output)["samples"]:
                sample_id = entry["id"]
                with self.subTest(sample=sample_id):
                    path = output / entry["file"]
                    receipt = json.loads(path.read_bytes())
                    source, approval = receipt["source"], receipt["approval"]
                    verified = verify_cli(path, entry["sha256"])
                    self.assertEqual(verified.returncode, 0, verified.stderr)
                    self.assertIn(OBSERVATIONS[sample_id], verified.stdout)
                    self.assertIn("Not a new execution", verified.stdout)
                    self.assertEqual(entry["markdown"], verified.stdout)
                    self.assertTrue(entry["markdown"].startswith("## PatchTrial verification\n"))
                    prefix, _, body = (output / f"{sample_id}.md").read_bytes().partition(b"\n\n")
                    self.assertIn(b"**Synthetic sample.**", prefix)
                    self.assertIn(b"no app was run", prefix.lower())
                    self.assertEqual(body, verified.stdout.encode("utf-8"))
                    for value in (sample_id, "example.invalid", source["team_id"], source["repository"],
                                  source["repository_id"], source["github_id"], source["number"], source["title"],
                                  source["note"], source["capture_sha256"], receipt["run_id"], approval["operator"],
                                  approval["proposal_id"], approval["approval_id"], approval["proposal_sha256"],
                                  approval["approval_sha256"], approval["approved_at"]):
                        self.assertNotIn(str(value), verified.stdout)

    def test_receipts_bind_distinct_demo_ids_to_canonical_capture_pins(self):
        ids = set()
        for entry in manifest_at(SAMPLES)["samples"]:
            with self.subTest(sample=entry["id"]):
                raw = (SAMPLES / entry["file"]).read_bytes()
                receipt = json.loads(raw)
                self.assertEqual(raw, receipt_text(receipt).encode("utf-8"))
                source, approval = receipt["source"], receipt["approval"]
                self.assertEqual(source["kind"], "local-retained-capture-fixture")
                self.assertEqual(source["url"], f"https://example.invalid/judge-samples/{entry['id']}")
                self.assertEqual(source["repository"], "fictional-demo-tracker/judge-fixtures")
                self.assertEqual(approval["operator"], "fictional-demo-reviewer")
                self.assertTrue(source["title"].startswith("Synthetic sample:"))
                self.assertTrue(source["note"].startswith("Synthetic sample"))
                self.assertEqual(source["worker_pin_kind"], "sha256-of-retained-capture-not-container-image")
                capture_sha256 = digest(receipt["result"]["evidence"]["captures"])
                self.assertEqual(source["capture_sha256"], capture_sha256)
                self.assertEqual(receipt["review"]["worker"]["image_id"], f"sha256:{capture_sha256}")
                for identifier in (receipt["run_id"], approval["proposal_id"], approval["approval_id"],
                                   source["number"], source["github_id"]):
                    self.assertNotIn(identifier, ids)
                    ids.add(identifier)

    def test_noop_move_succeeds_without_restoring_the_saved_estimate(self):
        noop = json.loads((SAMPLES / "kanboard-noop.json").read_bytes())["result"]
        fixed = json.loads((SAMPLES / "kanboard-fixed.json").read_bytes())["result"]
        self.assertEqual((noop["status"], noop["reason"]), ("HOLD", "REFERENCE_OUTCOME_MISMATCH"))
        self.assertIs(noop["checks"]["reference_matches"], False)
        captures = noop["evidence"]["captures"]
        fixed_captures = fixed["evidence"]["captures"]
        self.assertEqual(captures["baseline"], fixed_captures["baseline"])
        reference = captures["reference"]
        call, = reference["calls"]
        self.assertEqual((call["bridge_http"], call["cli"]["exit_code"]), (200, 0))
        self.assertIs(json.loads(call["cli"]["stdout"])["moved"], True)
        readback = json.loads(reference["after_sql"]["raw"])
        self.assertEqual(readback, reference["after_sql"]["state"])
        self.assertEqual(readback["tasks"][0][5], 0)
        expected = json.loads(fixed_captures["reference"]["after_sql"]["raw"])
        self.assertEqual(expected["tasks"][0][5], 5)
        expected["tasks"][0][5] = 0
        self.assertEqual(readback, expected)

    def test_official_cli_rejects_altered_download_bytes_at_original_digest(self):
        entry = manifest_at(SAMPLES)["samples"][0]
        raw = (SAMPLES / entry["file"]).read_bytes()
        with TemporaryDirectory() as directory:
            altered = Path(directory) / entry["file"]
            altered.write_bytes(raw + b"\n")
            result = verify_cli(altered, entry["sha256"])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("SHA-256 does not match", result.stderr)

    def test_official_cli_rejects_recorded_projection_even_at_exact_digest(self):
        projection = json.loads((SAMPLES / "kanboard-fixed.json").read_bytes())
        projection["presentation"] = {"kind": "recorded-redacted-projection"}
        projection.pop("approval")
        projection["result"]["evidence"].pop("captures")
        raw = receipt_text(projection).encode("utf-8")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "recorded-projection.json"
            path.write_bytes(raw)
            result = verify_cli(path, sha256(raw).hexdigest())
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Malformed receipt JSON or structure", result.stderr)
