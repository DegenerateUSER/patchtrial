"""Contract tests for the curated Linkding #815 bookmark preview."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode

from patchtrial.benchmark_verdict import evaluate


URLS = ("https://example.test:8080/", "https://example.test/", "https://other.test/")
STEPS = ("with-port", "without-port", "other-host")
SQL = {
    "integrity": "ok",
    "bookmarks": [[i, 1, url, "Saved fixture", 0] for i, url in enumerate(URLS, 1)],
    "profile_rules": [[1, "example.test demo"]],
    "tag_count": 0,
}


def calls(*, fixed):
    observations = []
    for i, (step, url) in enumerate(zip(STEPS, URLS, strict=True), 1):
        status = 200
        body = {
            "bookmark": {"id": i, "url": url, "website_title": "Saved fixture", "tag_names": []},
            "metadata": {"url": url, "title": "Saved fixture"},
            "auto_tags": ["demo"] if i != 3 else [],
        }
        if i == 1 and not fixed:
            status, body = 500, {"error_type": "InvalidCodepoint"}
        observations.append({
            "step": step, "tool": "run_benchmark_step", "bridge_http": 200,
            "app": {"method": "GET", "path": "/api/bookmarks/check/?" + urlencode({"url": url}),
                    "status": status, "body": body},
        })
    return observations


class LinkdingAutoTagsContract(unittest.TestCase):
    def test_real_preview_status_is_distinct_from_bridge_http(self):
        from benchmarks.linkding_auto_tags import comparison

        packet = comparison("a" * 64, SQL, calls(fixed=False), calls(fixed=True))
        result = evaluate(packet)
        self.assertEqual(result["verdict"], "VERIFIED")
        self.assertEqual(packet["builds"]["baseline"]["outcome"]["with-port"]["status"], 500)
        self.assertEqual(packet["builds"]["reference"]["outcome"]["with-port"]["auto_tags"], ["demo"])

    def test_success_without_suggestion_is_rejected(self):
        from benchmarks.linkding_auto_tags import comparison

        fixed = calls(fixed=True)
        fixed[0]["app"]["body"]["auto_tags"] = []
        result = evaluate(comparison("a" * 64, SQL, calls(fixed=False), fixed))
        self.assertEqual((result["verdict"], result["reason"]), ("REJECTED", "REFERENCE_OUTCOME_MISMATCH"))

    def test_control_must_keep_matching_and_nonmatching_hosts(self):
        from benchmarks.linkding_auto_tags import comparison

        fixed = calls(fixed=True)
        fixed[2]["app"]["body"]["auto_tags"] = ["demo"]
        self.assertEqual(evaluate(comparison("a" * 64, SQL, calls(fixed=False), fixed))["reason"], "CONTROL_MISMATCH")

    def test_final_bookmark_must_be_the_expected_saved_row(self):
        from benchmarks.linkding_auto_tags import comparison

        fixed = calls(fixed=True)
        fixed[0]["app"]["body"]["bookmark"]["id"] = 2
        self.assertEqual(evaluate(comparison("a" * 64, SQL, calls(fixed=False), fixed))["verdict"], "REJECTED")

    def test_baseline_must_reproduce_the_port_failure(self):
        from benchmarks.linkding_auto_tags import comparison

        self.assertEqual(evaluate(comparison("a" * 64, SQL, calls(fixed=True), calls(fixed=True)))["reason"],
                         "EXPECTED_FAILURE_NOT_REPRODUCED")

    def test_wrong_seed_or_missing_steps_cannot_verify(self):
        from benchmarks.linkding_auto_tags import comparison

        wrong = deepcopy(SQL)
        wrong["bookmarks"][0][1] = 2
        with self.assertRaisesRegex(ValueError, "Linkding preview seed"):
            comparison("a" * 64, wrong, calls(fixed=False), calls(fixed=True))
        with self.assertRaisesRegex(ValueError, "three Linkding preview steps"):
            comparison("a" * 64, SQL, calls(fixed=False), calls(fixed=True)[:-1])

    def test_wrong_step_binding_or_unmeasured_transport_fails(self):
        from benchmarks.linkding_auto_tags import comparison

        for field, value in (("step", "other-host"), ("bridge_http", 500), ("tool", "another-tool")):
            with self.subTest(field=field):
                fixed = calls(fixed=True)
                fixed[0][field] = value
                with self.assertRaisesRegex(ValueError, "Linkding preview call"):
                    comparison("a" * 64, SQL, calls(fixed=False), fixed)
        fixed = calls(fixed=True)
        fixed[0]["app"]["path"] = fixed[1]["app"]["path"]
        with self.assertRaisesRegex(ValueError, "Linkding preview observation"):
            comparison("a" * 64, SQL, calls(fixed=False), fixed)

    def test_changed_archive_is_rejected_before_extraction(self):
        from benchmarks.linkding_auto_tags import extract_archive

        with TemporaryDirectory() as folder:
            source = Path(folder) / "baseline.tar"
            source.write_bytes(b"Not the reviewed tar file")
            destination = Path(folder) / "app"
            with self.assertRaisesRegex(ValueError, "reviewed Linkding baseline archive"):
                extract_archive(source, destination, "baseline")
            self.assertFalse(destination.exists())
