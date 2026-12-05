"""Contract tests for the fixed Kanboard time-summary replay (not app evidence)."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks import kanboard_summary as summary
from patchtrial.benchmark_verdict import evaluate


def sample(spent, remaining, *, fixed, control="1.25"):
    def panel(task, estimate, actual, left):
        def row(label, number, inside):
            strong, suffix = (f"{number} hours", "") if inside else (number, " hours")
            return f"<li>{label}: <strong>{strong}</strong>{suffix}</li>"

        fields = row("Estimate", estimate, False) + row("Spent", actual, fixed) + row("Remaining", left, fixed)
        return (f'<section data-task-id="{task}"><div class="page-header"><h2>Time tracking</h2></div>'
                f'<div class="panel"><ul>{fields}</ul></div></section>')

    return ("<main>" + panel(101, "4", spent, remaining) + panel(102, "6", control, "4.75") + "</main>").encode()


class KanboardSummaryTests(unittest.TestCase):
    def setUp(self):
        self.before = sample("1.236", "2.764", fixed=False)
        self.after = sample("1.24", "2.76", fixed=True)

    def test_same_sqlite_seed_and_unchanged_displays_verify_the_rounded_hours(self):
        packet = summary.comparison(summary.SEED_SHA256, self.before, self.after)
        self.assertEqual(evaluate(packet)["verdict"], "VERIFIED")
        self.assertEqual(packet["builds"]["reference"]["outcome"], {"spent": "1.24 hours", "remaining": "2.76 hours"})
        self.assertEqual(packet["builds"]["baseline"]["control"], packet["builds"]["reference"]["control"])

    def test_successful_render_with_old_precision_is_rejected(self):
        old_in_updated_layout = sample("1.236", "2.764", fixed=True)
        packet = summary.comparison(summary.SEED_SHA256, self.before, old_in_updated_layout)
        result = evaluate(packet)
        self.assertEqual((result["verdict"], result["reason"]), ("REJECTED", "REFERENCE_OUTCOME_MISMATCH"))

    def test_changed_second_task_is_not_treated_as_the_same_control(self):
        after = sample("1.24", "2.76", fixed=True, control="1.26")
        result = evaluate(summary.comparison(summary.SEED_SHA256, self.before, after))
        self.assertEqual((result["verdict"], result["reason"]), ("HOLD", "CONTROL_MISMATCH"))

    def test_ambiguous_or_oversized_markup_is_refused(self):
        for bad in (self.after.replace(b"Remaining:", b"Spent:", 1), b" " * 8193, b"<!DOCTYPE main>" + self.after,
                    self.after.replace(b"</h2>", b"</h2>unrelated text", 1), self.after[:-1]):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                summary.observe(bad)

    def test_step_preserves_measured_cli_and_bridge_facts_separately(self):
        facts = {"transport": "local-php-cli", "exit_code": 0, "stdout": self.after.decode(), "stderr": "",
                 "stdout_sha256": sha256(self.after).hexdigest(), "database_before_sha256": summary.SEED_SHA256,
                 "database_after_sha256": summary.SEED_SHA256}
        call = {"step": "render-reference", "tool": "run_benchmark_step", "bridge_http": 200,
                "app": {"method": "POST", "path": "/fixture/render-time-summary", "status": 200, "body": facts}}
        record, raw = summary.capture_record(call, "reference")
        self.assertEqual(raw, self.after)
        self.assertEqual(set(record), {"step", "tool", "bridge_http", "cli"})
        self.assertEqual(record["cli"], facts)
        self.assertEqual(record["bridge_http"], 200)
        for key, value in (("exit_code", 7), ("exit_code", False), ("stderr", "warning"), ("stdout_sha256", "0" * 64),
                           ("database_after_sha256", "0" * 64)):
            with self.subTest(field=key, value=value):
                bad = deepcopy(call)
                bad["app"]["body"][key] = value
                with self.assertRaises(ValueError):
                    summary.capture_record(bad, "reference")
        for status in (502, 200.0):
            with self.subTest(bridge_status=status), self.assertRaises(ValueError):
                summary.capture_record(dict(call, bridge_http=status), "reference")

    def test_comparison_rejects_a_different_seed(self):
        with self.assertRaisesRegex(ValueError, "reviewed SQLite seed"):
            summary.comparison("0" * 64, self.before, self.after)

    def test_unreviewed_archive_fails_before_extraction(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            path, destination = root / "baseline.tar", root / "source"
            path.write_bytes(b"\0" * summary.ARCHIVE_BYTES)
            with self.assertRaisesRegex(ValueError, "reviewed archive"):
                summary.stage_archive(path, destination, "baseline")
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
